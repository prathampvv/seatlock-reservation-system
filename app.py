"""SeatLock. One admission per successful request, three shows."""
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPBearer

app = FastAPI(title="SeatLock", version="5.0")
secret = os.getenv("JWT_SECRET") or secrets.token_hex(32)
capacity = 24
bearer = HTTPBearer()
cache = None
if os.getenv("REDIS_URL"):
    import redis
    cache = redis.Redis.from_url(os.environ["REDIS_URL"], socket_timeout=2)


import threading
from contextlib import closing

_pool = None
_init = threading.Lock()


def postgres_pool(url):
    # Lazy initialization keeps pool threads out of the Celery parent process.
    global _pool
    if _pool is None:
        with _init:
            if _pool is None:
                from psycopg_pool import ConnectionPool
                pool = ConnectionPool(url, min_size=1, max_size=12, timeout=8, open=True)
                try:
                    with pool.connection() as db:
                        db.execute("SELECT pg_advisory_xact_lock(101)")
                        schema(db.execute)
                except Exception:
                    pool.close()
                    raise
                _pool = pool
    return _pool


def schema(query):
    query("""CREATE TABLE IF NOT EXISTS accounts(name TEXT PRIMARY KEY, salt TEXT, digest TEXT)""")
    query("""CREATE TABLE IF NOT EXISTS tickets(
        token TEXT PRIMARY KEY, owner TEXT NOT NULL, idem TEXT NOT NULL,
        ev INTEGER, price INTEGER, seat INTEGER NOT NULL CHECK(seat BETWEEN 1 AND 24),
        deadline BIGINT NOT NULL, state TEXT NOT NULL
        CHECK(state IN ('held','confirmed','expired','cancelled','declined')),
        UNIQUE(owner,idem))""")
    query("""CREATE UNIQUE INDEX IF NOT EXISTS live_seat ON tickets(ev,seat)
             WHERE state IN ('held','confirmed')""")

    query("""CREATE TABLE IF NOT EXISTS refunds(
        ticket_id TEXT PRIMARY KEY REFERENCES tickets(token),
        receipt TEXT UNIQUE NOT NULL, amount INTEGER NOT NULL, refunded_at BIGINT NOT NULL)""")
    query("CREATE INDEX IF NOT EXISTS due_holds ON tickets(deadline) WHERE state='held'")


@contextmanager
def transaction():
    url = os.getenv("DATABASE_URL")
    if url:
        with postgres_pool(url).connection() as db:
            def query(sql, *args):
                return db.execute(sql.replace("?", "%s"), args)
            yield query, int(time.time())
    else:
        with closing(sqlite3.connect(os.getenv("SEAT_DB","v3.db"),timeout=20)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            def query(sql, *args):
                return db.execute(sql, args)
            schema(query)
            yield query, int(time.time())


def limit(key, maximum):
    if cache:
        bucket = f"{key}:{int(time.time())//60}"
        count = cache.incr(bucket)
        if count == 1:
            cache.expire(bucket, 125)
        if count > maximum:
            raise HTTPException(429, "Try again next minute")


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.post("/session")
def session(request: Request):
    limit(request.client.host, 120)
    return {"token": jwt.encode({"sub":uuid.uuid4().hex, "exp":int(time.time())+86400},
                                secret, algorithm="HS256")}


def guest(auth=Depends(bearer)):
    try:
        owner = jwt.decode(auth.credentials, secret, algorithms=["HS256"],
                           options={"require":["exp","sub"]})["sub"]
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Session expired")
    limit(owner, 240)
    return owner


import hashlib
import io
from typing import Literal
from pydantic import BaseModel, Field
from fastapi import Response

events = ["Midnight Sessions", "Orbit Cinema", "Capital Cricket"]
prices = [1499, 999, 499]
columns = "token,seat,deadline,state,ev,price"


class Account(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_]{3,32}$")
    password: str = Field(min_length=10,max_length=120)


@app.post("/account/{mode}")
def account(mode:Literal["register","login"], body:Account, request:Request):
    limit("account"+request.client.host,20)
    name=body.name.lower()
    with transaction() as (q,_):
        row=q("SELECT salt,digest FROM accounts WHERE name=?",name).fetchone()
    salt=row[0] if row else secrets.token_hex(16)
    digest=hashlib.scrypt(body.password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
    if mode=="register":
        with transaction() as (q,_):
            if not q("INSERT INTO accounts VALUES(?,?,?) ON CONFLICT DO NOTHING",name,salt,digest).rowcount:
                raise HTTPException(409,"Username taken")
    elif not row or not secrets.compare_digest(digest,row[1]):
        raise HTTPException(401,"Invalid credentials")
    return {"name":name,"token":jwt.encode({"sub":"user:"+name,"exp":int(time.time())+86400},secret,algorithm="HS256")}


from datetime import datetime, timedelta, timezone, date

IST = timezone(timedelta(hours=5, minutes=30))
LEGACY = [(date(2027,1,16),18),(date(2027,1,16),21),(date(2027,1,17),18)]
HOURS = (18,21)


def encode(day,hour):
    if (day,hour) in LEGACY:
        return LEGACY.index((day,hour))
    return day.toordinal()*2 + HOURS.index(hour)


def decode(slot):
    if 0 <= slot < len(LEGACY):
        return LEGACY[slot]
    try:
        day,hour=date.fromordinal(slot//2),HOURS[slot%2]
    except (ValueError,OverflowError):
        raise HTTPException(422,"Invalid showtime")
    if encode(day,hour)!=slot:
        raise HTTPException(422,"Invalid showtime")
    return day,hour


def label(slot):
    day,hour=decode(slot)
    return f"{day:%d %b %Y}, {hour-12} PM IST"


def begins(slot):
    day,hour=decode(slot)
    return datetime(day.year,day.month,day.day,hour,tzinfo=IST)


def performance(event,slot):
    now=datetime.now(IST)
    if slot is None:
        slot=encode(now.date()+timedelta(days=1),18)
    start=begins(slot)
    if start<=now or (start.date()-now.date()).days>=30:
        raise HTTPException(422,"Select an upcoming show within 30 days")
    return slot*3+event


@app.get("/calendar")
def calendar():
    now=datetime.now(IST)
    days=[]
    for offset in range(30):
        day=now.date()+timedelta(days=offset)
        options=[dict(id=encode(day,h),time=f"{h-12} PM IST",available=h>now.hour) for h in HOURS]
        days.append(dict(date=day.isoformat(),options=options))
    return days


def ticket(row):
    data=dict(zip(("id","seat","expires","state","event","price"),row))
    data["event"],data["slot"]=(row[4]%3,row[4]//3)
    data["showtime"]=label(data["slot"])
    return data


@app.get("/inventory")
def inventory(event:int=0,slot:int|None=None):
    if event not in range(len(events)):
        raise HTTPException(404,"Unknown show")
    with transaction() as (q,now):
        event=performance(event,slot)
        seats=dict(q("SELECT seat,state FROM tickets WHERE ev=? AND (state='confirmed' OR (state='held' AND deadline>?))",event,now))
        return dict(slot=event//3,events=events,prices=prices,now=now,seats=[seats.get(i,"free") for i in range(1,25)])


@app.get("/mine")
def mine(owner=Depends(guest)):
    with transaction() as (q,now):
        q("UPDATE tickets SET state='expired' WHERE owner=? AND state='held' AND deadline<=?",owner,now)
        rows=q(f"""SELECT {columns},receipt,amount,refunded_at FROM tickets
                   LEFT JOIN refunds ON ticket_id=token WHERE owner=? ORDER BY deadline DESC""",owner)
        return dict(now=now,tickets=[dict(ticket(r),receipt=r[6],refund=r[7],refunded_at=r[8]) for r in rows])


@app.post("/holds")
def hold(event:int,seat:int,slot:int|None=None,idempotency_key:str=Header(min_length=8,max_length=128),owner=Depends(guest)):
    if event not in range(len(events)) or not 1<=seat<=capacity:
        raise HTTPException(422,"Invalid selection")
    event=performance(event,slot)
    with transaction() as (q,now):
        if os.getenv("DATABASE_URL"):
            q("SELECT pg_advisory_xact_lock(?,?)",event,seat)
            now=int(time.time())
        q("UPDATE tickets SET state='expired' WHERE ev=? AND seat=? AND state='held' AND deadline<=?",event,seat,now)
        old=q(f"SELECT {columns} FROM tickets WHERE owner=? AND idem=?",owner,idempotency_key).fetchone()
        if old:
            if (old[4],old[1])!=(event,seat):
                raise HTTPException(409,"Key already used for another selection")
            return ticket(old)
        token=uuid.uuid4().hex
        price=prices[(seat-1)//8]
        result=q("INSERT INTO tickets VALUES(?,?,?,?,?,?,?,'held') ON CONFLICT DO NOTHING",
                 token,owner,idempotency_key,event,price,seat,now+60)
        if not result.rowcount:
            raise HTTPException(409,"Seat taken. Pick another.")
        return ticket((token,seat,now+60,"held",event,price))
@app.post("/tickets/{token}/{action}")
def checkout(token:str, action:Literal["pay","cancel","decline"], owner=Depends(guest)):
    target = {"pay":"confirmed","cancel":"cancelled","decline":"declined"}[action]
    with transaction() as (q, _):
        row = q("SELECT token,seat,deadline,state,ev,price FROM tickets WHERE token=? AND owner=?" + (" FOR UPDATE" if os.getenv("DATABASE_URL") else ""),
                token,owner).fetchone()
        if not row:
            raise HTTPException(404,"Ticket not found")
        if row[3]=="held" and action=="pay" and begins(row[4]//3)<=datetime.now(IST):
            raise HTTPException(409,"Show has started")
        if row[3]=="held" and row[2]<=int(time.time()):
            raise HTTPException(409,"Ticket already expired")
        if row[3] not in ("held",target):
            raise HTTPException(409,"Ticket already "+row[3])
        q("UPDATE tickets SET state=? WHERE token=?",target,token)
        return ticket((*row[:3],target,*row[4:]))

@app.post("/refunds/{token}")
def refund(token:str,owner=Depends(guest)):
    """Cancel one paid demo ticket. Retries return the original receipt."""
    with transaction() as (q,now):
        lock=" FOR UPDATE" if os.getenv("DATABASE_URL") else ""
        row=q("SELECT state,price FROM tickets WHERE token=? AND owner=?"+lock,token,owner).fetchone()
        if not row:
            raise HTTPException(404,"Ticket not found")
        receipt=q("SELECT receipt,amount,refunded_at FROM refunds WHERE ticket_id=?",token).fetchone()
        if not receipt:
            if row[0]!="confirmed":
                raise HTTPException(409,"Only confirmed bookings can be refunded")
            receipt=(uuid.uuid4().hex,row[1],now)
            q("INSERT INTO refunds VALUES(?,?,?,?)",token,*receipt)
            q("UPDATE tickets SET state='cancelled' WHERE token=?",token)
        return dict(state="cancelled",receipt=receipt[0],amount=receipt[1],refunded_at=receipt[2],simulated=True)


def seat_label(code,seat):
    stands=("North","North East","East","South East","South","South West","West","North West")
    return f"{seat} - {stands[(seat-1)%8]} Stand" if code%3==2 else str(seat)


@app.get("/pass/{token}")
def download(token:str,owner=Depends(guest)):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.graphics.barcode import createBarcodeDrawing
    with transaction() as (q,_):
        row=q("SELECT ev,seat,price FROM tickets WHERE token=? AND owner=? AND state='confirmed'",token,owner).fetchone()
    if not row:
        raise HTTPException(404,"No confirmed ticket")
    buf=io.BytesIO()
    c=Canvas(buf,pagesize=(480,190))
    c.setFont("Helvetica-Bold",14)
    c.drawString(24,155,"SEATLOCK   /   DEMO PASS")
    c.setFont("Helvetica-Bold",24)
    c.drawString(24,110,events[row[0]%3])
    c.setFont("Helvetica",12)
    c.drawString(24,76,f"Seat {seat_label(row[0],row[1])}    /    INR {row[2]}")
    c.setFont("Helvetica",12)
    c.drawString(24,54,label(row[0]//3))
    c.setFont("Courier",10)
    c.drawString(24,32,token)
    createBarcodeDrawing("QR",value=token,width=135,height=135).drawOn(c,325,26)
    c.save()
    return Response(buf.getvalue(),media_type="application/pdf")


@app.get("/receipt/{token}")
def receipt_pdf(token:str,owner=Depends(guest)):
    import io
    from reportlab.pdfgen.canvas import Canvas
    with transaction() as (q,_):
        row=q("""SELECT ev,seat,amount,receipt,refunded_at FROM refunds
                 JOIN tickets ON token=ticket_id WHERE token=? AND owner=?""",token,owner).fetchone()
    if not row:
        raise HTTPException(404,"Refund receipt not found")
    code,seat,amount,number,stamp=row
    buf=io.BytesIO()
    c=Canvas(buf,pagesize=(480,420))
    c.setTitle("SeatLock | Refund receipt")
    c.setFillColorRGB(.07,.10,.14)
    c.rect(0,310,480,110,fill=1,stroke=0)
    c.setFillColorRGB(.82,1,.46)
    c.setFont("Helvetica-Bold",12)
    c.drawString(25,386,"SEATLOCK    /    REFUND RECEIPT")
    c.setFont("Helvetica-Bold",24)
    c.drawString(25,340,f"INR {amount:,} refunded")
    for i,(key,value) in enumerate([
        ("Event",events[code%3]),("Showtime",label(code//3)),("Seat",seat_label(code,seat)),
        ("Processed",datetime.fromtimestamp(stamp,IST).strftime("%d %b %Y, %I:%M:%S %p IST")),
        ("Receipt ID",number),("Ticket ID",token)]):
        c.setFillColorRGB(.32,.36,.4)
        c.setFont("Helvetica",11)
        c.drawString(25,274-i*37,key)
        c.setFillColorRGB(.07,.10,.14)
        c.setFont("Helvetica-Bold",11)
        c.drawString(130,274-i*37,value)
    c.setFont("Helvetica",10)
    c.drawString(25,35,"Demo transaction only. No money was transferred.")
    c.save()
    return Response(buf.getvalue(),media_type="application/pdf",headers={"Cache-Control":"private, no-store"})


@app.get("/stats")
def stats(x_admin_key:str=Header()):
    key=os.getenv("ADMIN_KEY")
    if not key or not secrets.compare_digest(key.encode(),x_admin_key.encode()):
        raise HTTPException(403,"Invalid admin key")
    with transaction() as (q,_):
        q("UPDATE tickets SET state='expired' WHERE state='held' AND deadline<=?",int(time.time()))
        data=[dict(show=name,confirmed=0,held=0,expired=0,cancelled=0,declined=0,
                   revenue=0,refunded=0,refund_amount=0,capacity=24*sum(o["available"] for d in calendar() for o in d["options"]),upcoming=0) for name in events]
        for code,state,count,total,refunds,amount in q("""SELECT ev,state,count(*),sum(price),
                 count(receipt),coalesce(sum(amount),0) FROM tickets LEFT JOIN refunds ON token=ticket_id
                 GROUP BY ev,state"""):
            item=data[code%3]
            item[state]+=count
            if state=="confirmed":
                item["revenue"]+=total
                if begins(code//3)>datetime.now(IST):
                    item["upcoming"]+=count
            item["refunded"]+=refunds
            item["refund_amount"]+=amount
        return data
