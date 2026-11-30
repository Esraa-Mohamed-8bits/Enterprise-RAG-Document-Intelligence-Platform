from __future__ import annotations

import uuid
from typing import Protocol, runtime_checkable


@runtime_checkable
class TaskQueue(Protocol):
    """Enqueues background work. Called only *after* the triggering DB transaction
    committed; a lost message is recovered by the periodic reconciler."""

    def enqueue_ingest(self, job_id: uuid.UUID) -> None: ...

    def enqueue_purge(self, document_id: uuid.UUID) -> None: ...
