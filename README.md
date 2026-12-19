# SeatLock | Concurrent ticket reservations

[![SeatLock integration](https://github.com/prathampvv/seatlock-reservation-system/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/prathampvv/seatlock-reservation-system/actions/workflows/tests.yml)

**Developed by [Pratham Verma](https://github.com/prathampvv)**

A FastAPI ticket reservation service for concerts, cinema and cricket. Buyers pick a date, showtime and seat, then have 60 seconds to complete simulated checkout. A confirmed ticket includes a QR pass. Cancelling it releases the seat and generates a full simulated refund receipt.

**[Try SeatLock live](https://seatlock-prathampvv.onrender.com)** · [API docs](https://seatlock-prathampvv.onrender.com/docs)

The free Render demo may take a minute to wake up. Try a guest booking, download a QR pass, then cancel it to see the refund receipt in booking history. Demo data is temporary and resets when the service restarts. The local Docker setup includes accounts, PostgreSQL, Redis and Celery.

## Application screenshots

![SeatLock event picker with Midnight Sessions, Orbit Cinema and Capital Cricket](docs/events.webp)

**Capital Cricket** · The East Stand has two seats left while the buyer holds seat 3. The countdown shows how long they have to complete checkout.

![Stadium map with the East Stand highlighted and 57 seconds remaining at checkout](docs/stadium.webp)

## Booking flow

1. Pick a concert, film or cricket match from a rolling 30-day calendar. Each event has 6 PM and 9 PM shows in India time with independent seat maps.
2. Choose a seat. For Capital Cricket, select one of eight stands around the oval. Each stand has a Platinum (₹1,499), Gold (₹999) and Silver (₹499) seat.
3. Confirm within 60 seconds to download a QR ticket. If checkout expires or the simulated payment fails, the seat becomes available again.
4. Cancel a paid ticket to release the seat. Open **My tickets → History & receipts** to download the refund PDF. The admin report tracks net simulated sales, refunds and upcoming occupancy.

## Architecture

The local Docker setup uses PostgreSQL as the source of truth for seat availability. Redis handles request limits and queues cleanup jobs for Celery.

```mermaid
flowchart TD
    UI[Browser] -->|Browse, hold, pay or cancel| API[FastAPI]
    API -->|Check request limits| R[(Redis)]
    API -->|Read inventory and record bookings and refunds| DB[(PostgreSQL)]
    B[Celery Beat] -->|Queue cleanup every 10 seconds| R
    R -->|Deliver cleanup job| W[Celery worker]
    W -->|Expire unpaid holds| DB
```

The public Render demo uses guest sessions and temporary SQLite storage.

## Technology

| Component | Role |
|---|---|
| Python, FastAPI and JWT | Guest sessions, account access and booking APIs |
| PostgreSQL | Seat allocation, ownership and refund records |
| Redis and Celery | Request limits and scheduled hold cleanup |
| HTML, CSS, JavaScript and SVG | Interactive seat maps and cricket ground |
| Docker Compose, GitHub Actions and Locust | Local services, integration checks and load testing |

## What happens when two buyers pick the same seat?

PostgreSQL takes a transaction-scoped advisory lock for the show and seat. Requests for unrelated seats can proceed independently. A partial unique index prevents two active claims on the same seat. A unique owner and idempotency key pair lets the client retry a hold. Checkout and refund lock the ticket row. The refund ledger permits only one receipt per ticket.

Inventory reads filter out expired holds immediately. Celery also sweeps expired records every ten seconds. Redis backs the worker queue and fixed-window rate limits. Each PostgreSQL process opens a bounded connection pool on demand.

## Run locally
Install Python 3.12 and Docker Desktop with Compose. Run from the repository root.

~~~powershell
python setup.py
docker compose up --build -d
docker compose ps
~~~

Open [SeatLock](http://127.0.0.1:8003) or [API docs](http://127.0.0.1:8003/docs). The setup script creates a private .env with random signing and reporting keys. Use V3_ADMIN_KEY for the sales report. Stop with docker compose down. Data stays in the project volume.

Try Capital Cricket in two browser sessions. Hold an East Stand seat, check that the other browser sees it as unavailable, and switch showtime to verify that inventory is independent. Pay, download the pass, then cancel and check History & receipts. Register before booking if you want to return to tickets across sessions.

## Local performance study

| Target users | Mean latency before → after | P95 before → after | Requests/s before → after |
|---:|---:|---:|---:|
| 10 | 38.82 → 10.68 ms | 150 → 20 ms | 18.62 → 20.05 |
| 50 | 99.88 → 10.67 ms | 280 → 22 ms | 74.99 → 90.89 |
| 100 | 422.11 → 66.94 ms | 850 → 220 ms | 84.85 → 143.72 |
| 200 | 932.29 → 234.63 ms | 2,500 → 630 ms | 76.44 → 145.35 |

![Baseline versus optimized mean latency and throughput](docs/benchmark.svg)

In a 100-user Locust run, mean latency fell from **422.11 to 66.94 ms** and throughput rose from **84.85 to 143.72 requests/s**. P95 fell from 850 to 220 ms. The changes combined connection pooling, narrower locks, initialization outside the request path and targeted expiry. The runs did not isolate individual changes.

[Data and test settings](docs/benchmarks.csv) cover the V3 baseline and the optimized backend candidate before the calendar and refunds were added. Each point represents a single local run including ramp-up. The 200-user run reached full load for about 44 seconds. Expected 409 seat conflicts count as handled requests. The workload measures inventory, holds and cancellations, excluding payments and refunds.

## Verification
The image build runs disposable SQLite checks. GitHub Actions also runs the booking and refund tests on a fresh PostgreSQL stack. The 100-request race uses 20 threads. The workflow expects an empty database.

To benchmark this version, install Locust in a Python 3.12 virtual environment and run the isolated test driver.

~~~powershell
python -m pip install locust==2.48.0
python seatlock_load.py --users 100
~~~

The runner creates and removes a temporary Compose project. Reports stay in the ignored load-results folder. Supported targets are 10, 50, 100 and 200 users.

## Demo boundaries
All payments and refunds are simulated. The 30-day calendar uses India time. Tokens are kept in browser storage. Credentials in Compose are local demo defaults. Keep the service on loopback. A production rollout would need managed credentials, hardened sessions, real payment reconciliation and admission validation.

## About the author

I'm Pratham Verma, a 2025 Computer Science and Engineering graduate from VIT Vellore specialising in Information Security. 

I built SeatLock as a personal project to answer a question I had about ticket booking. When hundreds of people try to reserve seats at once, how can the system prevent double bookings without making everyone wait? I used Locust to test competing requests and measure how changes to PostgreSQL locking and connection pooling affected response times.

[![GitHub profile](https://img.shields.io/badge/GitHub-prathampvv-24292F?logo=github&logoColor=white)](https://github.com/prathampvv)
[![LinkedIn profile](https://img.shields.io/badge/LinkedIn-Pratham%20Verma-0A66C2)](https://www.linkedin.com/in/prathampvv/)
[![Email Pratham](https://img.shields.io/badge/Email-prathampv110%40gmail.com-B3261E?logo=gmail&logoColor=white)](mailto:prathampv110@gmail.com)
