from fastapi import APIRouter

from app.api import alerts, apartments, auth, health, memory, runs, sessions

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router, prefix="/api/v1")
api_router.include_router(sessions.router, prefix="/api/v1")
api_router.include_router(runs.router, prefix="/api/v1")
api_router.include_router(memory.router, prefix="/api/v1")
api_router.include_router(apartments.router, prefix="/api/v1")
api_router.include_router(alerts.router, prefix="/api/v1")
