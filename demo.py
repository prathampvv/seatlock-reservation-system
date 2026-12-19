import os, tempfile, secrets, time, statistics
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
import app


def test(c):
    def user():
        return {"Authorization":"Bearer "+c.post("/session").json()["token"]}
    a,b=user(),user()
    def hold(i,ev=0,seat=1):
        return c.post(f"/holds?event={ev}&seat={seat}",headers={**a,"Idempotency-Key":f"attempt-{i}"})
    with ThreadPoolExecutor(20) as pool:
        results=list(pool.map(hold,range(100)))
    assert sum(r.status_code==409 for r in results)==99
    winner=next(i for i,r in enumerate(results) if r.status_code==200)
    t=results[winner].json()
    assert hold(winner).json()==t
    assert hold(101,1).is_success
    url="/tickets/"+t["id"]
    assert c.post(url+"/pay",headers=b).status_code==404
    for _ in range(2):
        assert c.post(url+"/pay",headers=a).json()["state"]=="confirmed"
    assert c.post(url+"/cancel",headers=a).status_code==409
    assert c.get("/pass/"+t["id"],headers=a).content.startswith(b"%PDF")
    assert c.get("/pass/"+t["id"],headers=b).status_code==404
    body=dict(name="test_user",password=secrets.token_hex(12))
    assert c.post("/account/register",json=body).is_success
    assert c.post("/account/login",json=body).is_success
    assert c.get("/stats",headers={"X-Admin-Key":os.environ["ADMIN_KEY"]}).json()[0]["revenue"]==1499
    for i,action in enumerate(["cancel","decline"],102):
        x=hold(i,2,22).json()
        assert c.post("/tickets/"+x["id"]+"/"+action,headers=a).is_success
    print("100 requests, one winner, 99 conflicts. Cross-event, retry, ownership, PDF, accounts and revenue passed.")


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(SEAT_DB=tmp+"/demo.db",DATABASE_URL="",ADMIN_KEY=secrets.token_hex(24))
        app.cache=None
        with TestClient(app.app) as c:
            test(c)
            with app.transaction() as (q,_):
                q("UPDATE tickets SET deadline=0 WHERE state='held'")
            assert c.get("/inventory?event=1").json()["seats"][0]=="free"
            print("Expiry passed")

def test_refund(c):
    def session():
        return {"Authorization":"Bearer "+c.post("/session").json()["token"]}
    a,b=session(),session()
    def book(i,slot):
        return c.post(f"/holds?event=0&seat=11&slot={slot}",headers={**a,"Idempotency-Key":"refund-test-"+str(i)}).json()["id"]
    days=c.get("/calendar").json()
    assert len(days)==30
    early,late=[o["id"] for o in days[1]["options"]]
    first,second=book(1,early),book(2,late)
    path="/refunds/"+first
    assert c.post(path,headers=a).status_code==409
    for key in [first,second]:
        assert c.post("/tickets/"+key+"/pay",headers=a).is_success
    assert c.post(path,headers=b).status_code==404
    with ThreadPoolExecutor(8) as pool:
        results=list(pool.map(lambda _:c.post(path,headers=a).json(),range(8)))
    assert len({r["receipt"] for r in results})==1
    assert results[0]["amount"]==999
    assert c.get("/pass/"+first,headers=a).status_code==404
    assert c.get("/pass/"+second,headers=a).content.startswith(b"%PDF")
    assert c.get("/inventory").json()["seats"][10]=="free"
    assert c.get(f"/inventory?slot={late}").json()["seats"][10]=="confirmed"
    assert any(t["receipt"]==results[0]["receipt"] for t in c.get("/mine",headers=a).json()["tickets"])
    stat=c.get("/stats",headers={"X-Admin-Key":os.environ["ADMIN_KEY"]}).json()[0]
    assert stat["refunded"]==1 and stat["refund_amount"]==999 and stat["revenue"]==2498
    assert c.get("/receipt/"+first,headers=a).content.startswith(b"%PDF")
    assert c.get("/receipt/"+first,headers=b).status_code==404
    assert c.get("/receipt/"+second,headers=a).status_code==404
    assert c.get("/inventory?slot=-1").status_code==422
    book(3,early)
    assert c.post(path,headers=a).json()==results[0]
    assert c.get("/inventory").json()["seats"][10]=="held"
    print("Refund, retry, owner, history, balance, pass, showtime and rebooking checks passed")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["SEAT_DB"]=tmp+"/refund.db"
        with TestClient(app.app) as client:
            test(client)
            test_refund(client)
