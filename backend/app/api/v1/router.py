from fastapi import APIRouter

from app.api.v1 import auth, documents, health, org, rag, workspaces

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(org.router)
api_router.include_router(workspaces.router)
api_router.include_router(documents.router)
api_router.include_router(rag.router)

# Phase 5+ routers (evaluation) are mounted here; their
# contracts are specified in docs/04-api-contracts.md.
