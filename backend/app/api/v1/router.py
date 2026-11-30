from fastapi import APIRouter

from app.api.v1 import auth, health, org, workspaces

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(org.router)
api_router.include_router(workspaces.router)

# Phase 3+ routers (documents, search, chat, evaluation) are mounted here; their
# contracts are specified in docs/04-api-contracts.md.
