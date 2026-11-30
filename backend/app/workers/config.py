"""Celery application.

Reliability settings:
- ``acks_late`` + ``reject_on_worker_lost``: a task is acknowledged only after it
  finishes, so a crashed worker's task is redelivered (tasks are idempotent).
- ``prefetch_multiplier=1``: long CPU-bound tasks are not hoarded by one worker.
- Broker visibility timeout > hard time limit, so running tasks are not redelivered
  while still executing.
"""

from __future__ import annotations

from celery import Celery

from app.core.config import Settings

INGEST_TASK = "nexadocs.ingest_document"
PURGE_TASK = "nexadocs.purge_document"
RECONCILE_TASK = "nexadocs.reconcile"
INGEST_QUEUE = "ingest"
MAINTENANCE_QUEUE = "maintenance"


def make_celery(settings: Settings, *, include_tasks: bool = False) -> Celery:
    """Build a Celery app. The API uses one only to *send* tasks (no task modules
    imported); workers build it with ``include_tasks=True``."""
    broker = settings.redis_url.get_secret_value()
    app = Celery("nexadocs", broker=broker, include=["app.workers.tasks"] if include_tasks else [])
    hard_limit = settings.ingest_timeout_seconds + 60
    app.conf.update(
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_ignore_result=True,
        task_serializer="json",
        accept_content=["json"],
        task_soft_time_limit=settings.ingest_timeout_seconds,
        task_time_limit=hard_limit,
        broker_transport_options={
            "visibility_timeout": max(settings.job_lease_seconds, hard_limit + 60)
        },
        broker_connection_retry_on_startup=True,
        task_routes={
            INGEST_TASK: {"queue": INGEST_QUEUE},
            PURGE_TASK: {"queue": MAINTENANCE_QUEUE},
            RECONCILE_TASK: {"queue": MAINTENANCE_QUEUE},
        },
        beat_schedule={"reconcile": {"task": RECONCILE_TASK, "schedule": 300.0}},
        worker_hijack_root_logger=False,
        worker_redirect_stdouts=False,  # our handler already writes JSON to stdout
    )
    return app
