"""Worker entry point: ``celery -A app.workers.celery_app worker``."""

from __future__ import annotations

from typing import Any

from celery.signals import setup_logging

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.workers.config import make_celery


@setup_logging.connect
def _configure_logging(**_: Any) -> None:
    """Use the application's structured (JSON) logging instead of Celery's defaults.

    Connecting to this signal stops Celery from installing its own handlers.
    """
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)


celery_app = make_celery(get_settings(), include_tasks=True)
