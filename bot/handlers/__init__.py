"""Bot routers package."""

from aiogram import Router

from bot.handlers.admin import router as admin_router
from bot.handlers.common import router as common_router
from bot.handlers.game import router as game_router
from bot.handlers.guide import router as guide_router


def get_main_router() -> Router:
    root = Router()
    root.include_router(admin_router)
    root.include_router(game_router)
    root.include_router(guide_router)
    root.include_router(common_router)
    return root
