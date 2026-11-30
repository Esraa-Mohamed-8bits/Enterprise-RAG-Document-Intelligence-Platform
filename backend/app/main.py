"""FastAPI application factory."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

import httpx
from anyio import to_thread
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app import __version__
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.db.engine import create_engine
from app.db.session import make_session_factory
from app.health.checks import DependencyCheck, postgres_check, qdrant_check, redis_check
from app.ports.llm import LLMProvider
from app.ports.storage import ObjectStorage
from app.ports.tasks import TaskQueue
from app.ports.vector_index import VectorIndex
from app.retrieval.pipeline import RetrievalPipeline
from app.services.rate_limit import RateLimiter, RedisRateLimiter
from app.wiring import QueryModels, build_llm, build_query_models, build_storage, build_vector_index
from app.workers.config import make_celery
from app.workers.queue import CeleryTaskQueue

logger = get_logger(__name__)

DEFAULT_BODY_LIMIT = 1024 * 1024  # JSON bodies
MULTIPART_OVERHEAD = 1024 * 1024


def create_app(
    settings: Settings | None = None,
    *,
    dependency_checks: Sequence[DependencyCheck] | None = None,
    rate_limiter: RateLimiter | None = None,
    storage: ObjectStorage | None = None,
    vector_index: VectorIndex | None = None,
    task_queue: TaskQueue | None = None,
    llm: LLMProvider | None = None,
    query_models: QueryModels | None = None,
) -> FastAPI:
    """Build the application.

    Tests may inject fakes for readiness probes, the rate limiter, object storage,
    the vector index and the task queue. The database engine and Redis client are
    always created; neither connects until first use.
    """
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        redis = Redis.from_url(settings.redis_url.get_secret_value())
        qdrant_headers = (
            {"api-key": settings.qdrant_api_key.get_secret_value()}
            if settings.qdrant_api_key
            else None
        )
        qdrant = httpx.AsyncClient(base_url=settings.qdrant_url, headers=qdrant_headers)
        app.state.settings = settings
        app.state.db_engine = engine
        app.state.session_factory = make_session_factory(engine)
        app.state.redis = redis
        app.state.rate_limiter = rate_limiter or RedisRateLimiter(redis)
        app.state.storage = storage or build_storage(settings)
        # The API never embeds documents, so it does not need the vector dimension.
        app.state.vector_index = vector_index or build_vector_index(settings, dense_dimension=None)
        app.state.task_queue = task_queue or CeleryTaskQueue(make_celery(settings))
        app.state.llm = llm or build_llm(settings)
        # Query-time models load once per process (from the image's model cache).
        models: QueryModels = (
            query_models
            if query_models is not None
            else await to_thread.run_sync(build_query_models, settings)
        )
        app.state.token_counter = models.counter
        app.state.retrieval_pipeline = RetrievalPipeline(
            embedder=models.embedder,
            sparse=models.sparse,
            index=app.state.vector_index,
            reranker=models.reranker,
            llm=app.state.llm,
            counter=models.counter,
        )
        app.state.dependency_checks = (
            list(dependency_checks)
            if dependency_checks is not None
            else [postgres_check(engine), redis_check(redis), qdrant_check(qdrant)]
        )
        logger.info("startup", environment=settings.environment.value, version=__version__)
        try:
            yield
        finally:
            await qdrant.aclose()
            await redis.aclose()
            await engine.dispose()
            logger.info("shutdown")

    docs_enabled = settings.enable_docs
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        docs_url=f"{settings.api_prefix}/docs" if docs_enabled else None,
        redoc_url=f"{settings.api_prefix}/redoc" if docs_enabled else None,
        openapi_url=f"{settings.api_prefix}/openapi.json" if docs_enabled else None,
    )
    # Make settings available even when the lifespan is not run (e.g. some test clients).
    app.state.settings = settings

    register_exception_handlers(app)

    # Middleware order: the last added runs first (outermost).
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
        )
    app.add_middleware(
        BodySizeLimitMiddleware,
        default_limit=DEFAULT_BODY_LIMIT,
        upload_limit=settings.max_upload_bytes + MULTIPART_OVERHEAD,
        upload_path=re.compile(rf"{re.escape(settings.api_prefix)}/workspaces/[^/]+/documents"),
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_deployed)
    app.add_middleware(RequestContextMiddleware)

    app.include_router(api_router, prefix=settings.api_prefix)
    return app


def app_factory() -> FastAPI:
    """Entry point for ``uvicorn --factory app.main:app_factory``."""
    return create_app()
