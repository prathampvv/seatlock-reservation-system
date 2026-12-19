import os
from celery import Celery
from app import transaction

worker = Celery("seatlock", broker=os.environ["REDIS_URL"])
worker.conf.beat_schedule = {
    "cleanup": {"task": "cleanup", "schedule": 10.0}
}

@worker.task(name="cleanup")
def cleanup():
    # Requests also expire holds, so a worker outage cannot extend a hold.
    with transaction() as (query, now):
        query("UPDATE tickets SET state='expired' WHERE state='held' AND deadline<=?", now)
