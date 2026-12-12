"""AuthMiddleware (version-guarded fast path) and RateLimitMiddleware."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from config import config
from database.json_manager import db


class AuthMiddleware(BaseMiddleware):
    """Checks banned users, bot_enabled, maintenance_mode, and tracks known_groups."""

    def __init__(self) -> None:
        self._cached_admins_ver = -1
        self._cached_settings_ver = -1
        self._admin_ids: set[int] = set(config.owner_ids)
        self._banned_ids: set[int] = set()
        self._bot_enabled = True
        self._maintenance_mode = False
        self._known_group_ids: set[int] = set()

    async def _sync_caches(self) -> None:
        adm_ver = db.table_version("admins")
        set_ver = db.table_version("settings")
        if adm_ver != self._cached_admins_ver:
            admins = await db.load("admins")
            self._admin_ids = set(admins.get("admin_ids", [])) | config.owner_ids
            self._banned_ids = set(admins.get("banned_ids", []))
            self._cached_admins_ver = adm_ver
        if set_ver != self._cached_settings_ver:
            settings = await db.load("settings")
            self._bot_enabled = bool(settings.get("bot_enabled", True))
            self._maintenance_mode = bool(settings.get("maintenance_mode", False))
            self._cached_settings_ver = set_ver

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        await self._sync_caches()

        user = getattr(event, "from_user", None)
        chat = getattr(event, "chat", None)
        if chat is None and isinstance(event, CallbackQuery) and event.message:
            chat = event.message.chat

        # Track known groups automatically
        if chat is not None and chat.type in ("group", "supergroup") and chat.id not in self._known_group_ids:
            self._known_group_ids.add(chat.id)
            groups = await db.load("known_groups")
            gid = str(chat.id)
            if gid not in groups:
                groups[gid] = {
                    "id": chat.id,
                    "title": chat.title or "Group",
                    "type": chat.type,
                    "added_at": int(time.time()),
                }
                await db.save("known_groups", groups)

        if user is not None:
            uid = user.id
            is_owner = uid in config.owner_ids
            is_admin = uid in self._admin_ids or is_owner
            data["is_owner"] = is_owner
            data["is_admin"] = is_admin

            if uid in self._banned_ids and not is_owner:
                if isinstance(event, CallbackQuery):
                    await event.answer("🚫 You are banned from using this bot.", show_alert=True)
                return None

            if not self._bot_enabled and not is_owner:
                if isinstance(event, Message):
                    await event.answer("⏸️ Bot is currently disabled by the owner.")
                elif isinstance(event, CallbackQuery):
                    await event.answer("⏸️ Bot is currently disabled.", show_alert=True)
                return None

            if self._maintenance_mode and not is_admin:
                if isinstance(event, Message):
                    await event.answer("🛠️ Bot is under maintenance. Please try again shortly.")
                elif isinstance(event, CallbackQuery):
                    await event.answer("🛠️ Maintenance mode active.", show_alert=True)
                return None

        return await handler(event, data)


class RateLimitMiddleware(BaseMiddleware):
    """Anti-spam rate limiter with turn-action debounce on gameplay callbacks."""

    def __init__(self) -> None:
        self._last_msg: dict[int, float] = {}
        self._last_tp_click: dict[int, float] = {}
        self._recent_hits: dict[int, deque[float]] = defaultdict(lambda: deque(maxlen=12))

    def prune(self, max_age: float = 120.0) -> int:
        now = time.monotonic()
        stale = [uid for uid, ts in self._last_msg.items() if now - ts > max_age]
        for uid in stale:
            self._last_msg.pop(uid, None)
            self._recent_hits.pop(uid, None)
        stale_tp = [uid for uid, ts in self._last_tp_click.items() if now - ts > max_age]
        for uid in stale_tp:
            self._last_tp_click.pop(uid, None)
        return len(stale) + len(stale_tp)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        # Turn spam control: 0.3s double-tap debounce on Teen Patti gameplay buttons
        if isinstance(event, CallbackQuery) and event.data and event.data.startswith("tp:"):
            if event.from_user:
                now_tp = time.monotonic()
                uid_tp = event.from_user.id
                if (now_tp - self._last_tp_click.get(uid_tp, 0.0)) < 0.3:
                    await event.answer("⏳ Easy! Processing your previous tap...", show_alert=False)
                    return None
                self._last_tp_click[uid_tp] = now_tp
            return await handler(event, data)

        if data.get("is_admin"):
            return await handler(event, data)

        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)

        settings = await db.get_settings()
        if not settings.get("antispam_enabled", True):
            return await handler(event, data)

        now = time.monotonic()
        uid = user.id
        min_gap = float(settings.get("rate_limit_seconds", 1.2))
        flood_count = int(settings.get("flood_count", 6))

        last = self._last_msg.get(uid, 0.0)
        hits = self._recent_hits[uid]
        hits.append(now)

        # Flood window: > flood_count messages within 5 seconds
        recent_5s = sum(1 for t in hits if now - t <= 5.0)
        if recent_5s > flood_count:
            if isinstance(event, CallbackQuery):
                await event.answer("⏳ Slow down! Too many requests.", show_alert=False)
            return None

        if isinstance(event, Message) and (now - last) < min_gap:
            return None

        self._last_msg[uid] = now
        return await handler(event, data)
