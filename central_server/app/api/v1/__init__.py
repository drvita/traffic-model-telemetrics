from fastapi import APIRouter

from app.api.v1 import auth, clients, devices, events, faces

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(auth.router)
api_v1_router.include_router(events.router)
api_v1_router.include_router(devices.router)
api_v1_router.include_router(clients.router)
api_v1_router.include_router(faces.router)

__all__ = ["api_v1_router"]
