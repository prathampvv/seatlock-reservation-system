"""Standalone SeatLock portfolio demo. Start with uvicorn public_demo:app."""
import os
import tempfile
from collections import Counter
from pathlib import Path
from time import time

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse

# A fresh, single-process database with no external service credentials.
for key in ("DATABASE_URL", "REDIS_URL", "ADMIN_KEY", "JWT_SECRET"):
    os.environ.pop(key, None)
storage = tempfile.TemporaryDirectory(prefix="seatlock-demo-")
os.environ["SEAT_DB"] = str(Path(storage.name) / "demo.db")

from app import app

page = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
page = page.replace("</header>", """</header>
<style>#account,details:not(#past){display:none}</style>
<p role="note">Guest demo · Bookings are temporary. Payments and refunds are simulated.
<a href="https://github.com/prathampvv/seatlock-reservation-system">Source code</a></p>""")
page = page.replace("refresh();setInterval(refresh,2000)",
                    "refresh();setInterval(()=>{if(!document.hidden)refresh()},4000)")
# Keep the interactive API documentation limited to the guest experience.
app.router.routes[:] = [route for route in app.router.routes
                        if not route.path.startswith(("/account", "/stats"))]
counts = Counter()
minute = 0


@app.middleware("http")
async def public_limits(request: Request, call_next):
    global minute
    window = int(time() // 60)
    if window != minute:
        counts.clear()
        minute = window
    path = request.url.path
    if path == "/health":
        return JSONResponse({"status": "ok"})
    client = request.client.host if request.client else "unknown"
    key = (client, request.method)
    counts[key] += 1
    if counts[key] > (60 if request.method == "POST" else 300):
        return JSONResponse({"detail": "Please retry in a minute."}, status_code=429)
    if path == "/" and request.method == "GET":
        response = HTMLResponse(page)
    else:
        response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response
