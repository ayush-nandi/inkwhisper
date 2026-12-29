from fastapi import APIRouter

from app.api.v1.endpoints import books, chat, health, podcasts, voice

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(books.router)
api_router.include_router(chat.router)
api_router.include_router(podcasts.router)
api_router.include_router(voice.router)
