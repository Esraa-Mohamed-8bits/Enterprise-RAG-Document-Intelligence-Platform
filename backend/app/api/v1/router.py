from fastapi import APIRouter

from app.api.v1 import health

api_router = APIRouter()
api_router.include_router(health.router)

# Phase 2+ routers (auth, workspaces, documents, search, chat, evaluation) are
# mounted here; their contracts are specified in docs/04-api-contracts.md.
