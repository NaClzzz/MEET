from fastapi import APIRouter

from app.api.v1.auth import router as auth_router
from app.api.v1.materials import router as materials_router
from app.api.v1.meetings import router as meetings_router
from app.api.v1.transcriptions import router as transcriptions_router

# v1 版本总路由
api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(meetings_router)
api_router.include_router(materials_router)
api_router.include_router(transcriptions_router)
