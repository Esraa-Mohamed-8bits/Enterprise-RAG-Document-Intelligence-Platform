from __future__ import annotations

import uuid

from celery import Celery

from app.workers.config import INGEST_QUEUE, INGEST_TASK, MAINTENANCE_QUEUE, PURGE_TASK


class CeleryTaskQueue:
    """Sends tasks by name, so the API process never imports worker code or ML libraries."""

    def __init__(self, app: Celery) -> None:
        self._app = app

    def enqueue_ingest(self, job_id: uuid.UUID) -> None:
        self._app.send_task(INGEST_TASK, args=[str(job_id)], queue=INGEST_QUEUE)

    def enqueue_purge(self, document_id: uuid.UUID) -> None:
        self._app.send_task(PURGE_TASK, args=[str(document_id)], queue=MAINTENANCE_QUEUE)


class RecordingTaskQueue:
    """Test double: records what would have been enqueued."""

    def __init__(self) -> None:
        self.ingest: list[uuid.UUID] = []
        self.purge: list[uuid.UUID] = []

    def enqueue_ingest(self, job_id: uuid.UUID) -> None:
        self.ingest.append(job_id)

    def enqueue_purge(self, document_id: uuid.UUID) -> None:
        self.purge.append(document_id)
