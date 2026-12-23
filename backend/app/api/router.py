from fastapi import APIRouter

from app.api.v1.endpoints import admin_users, auth, config, demo_chat, health, terminals, users

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(admin_users.router)
# 가입자 승인 관리 API: signup 기능이 꺼진 납품 구성에서는 라우터 가드가 404로 응답한다.
api_router.include_router(users.router)
api_router.include_router(config.router)
api_router.include_router(terminals.router)
api_router.include_router(demo_chat.router)
