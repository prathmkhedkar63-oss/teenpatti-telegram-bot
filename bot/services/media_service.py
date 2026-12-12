"""Media, avatar caching, TelegramRetryAfter backoff, and HTML fallback service."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, Message

from database.json_manager import db


class MediaService:
    """Handles photo sending/editing with 429 backoff, avatar caching, and text fallback."""

    def __init__(self) -> None:
        # Bounded avatar cache: user_id -> (bytes_or_none, expires_at)
        self._avatars: OrderedDict[int, tuple[bytes | None, float]] = OrderedDict()
        self._max_avatars = 24
        self._avatar_ttl = 300.0
        self._chat_backoff_until: dict[int, float] = {}

    def prune_avatars(self) -> int:
        now = time.monotonic()
        expired = [uid for uid, (_, exp) in self._avatars.items() if exp <= now]
        for uid in expired:
            self._avatars.pop(uid, None)
        return len(expired)

    def clear_all(self) -> int:
        cnt = len(self._avatars)
        self._avatars.clear()
        return cnt

    async def get_avatar_bytes(self, bot: Bot, user_id: int) -> bytes | None:
        if user_id < 0:  # AI bots
            return None
        now = time.monotonic()
        cached = self._avatars.get(user_id)
        if cached is not None:
            data, exp = cached
            if exp > now:
                self._avatars.move_to_end(user_id)
                return data
            self._avatars.pop(user_id, None)

        try:
            return await asyncio.wait_for(self._fetch_avatar(bot, user_id, now), timeout=1.5)
        except Exception:
            self._avatars[user_id] = (None, now + 60.0)  # don't retry for a minute
            return None

    async def _fetch_avatar(self, bot: Bot, user_id: int, now: float) -> bytes | None:
        avatar_bytes: bytes | None = None
        try:
            photos = await bot.get_user_profile_photos(user_id, limit=1)
            if photos.total_count > 0 and photos.photos:
                smallest = photos.photos[0][0]
                file_obj = await bot.get_file(smallest.file_id)
                if file_obj.file_path:
                    buf = await bot.download_file(file_obj.file_path)
                    if buf is not None:
                        avatar_bytes = buf.read()
        except Exception:
            avatar_bytes = None

        self._avatars[user_id] = (avatar_bytes, now + self._avatar_ttl)
        while len(self._avatars) > self._max_avatars:
            self._avatars.popitem(last=False)
        return avatar_bytes

    async def _respect_backoff(self, chat_id: int) -> None:
        until = self._chat_backoff_until.get(chat_id, 0.0)
        delay = until - time.monotonic()
        if delay > 0:
            await asyncio.sleep(min(delay, 10.0))

    async def send_scene(
        self,
        bot: Bot,
        chat_id: int,
        image_bytes: bytes | None,
        caption: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        filename: str = "teenpatti.jpg",
    ) -> Message | None:
        await self._respect_backoff(chat_id)
        settings = await db.get_settings()
        use_images = bool(settings.get("media_images_enabled", True)) and image_bytes is not None

        for attempt in range(2):
            try:
                if use_images and image_bytes is not None:
                    photo = BufferedInputFile(image_bytes, filename=filename)
                    return await bot.send_photo(
                        chat_id=chat_id,
                        photo=photo,
                        caption=caption[:1024],
                        parse_mode="HTML",
                        reply_markup=reply_markup,
                    )
                return await bot.send_message(
                    chat_id=chat_id,
                    text=caption[:4096],
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                )
            except TelegramRetryAfter as e:
                self._chat_backoff_until[chat_id] = time.monotonic() + float(e.retry_after)
                if attempt == 0:
                    await asyncio.sleep(min(float(e.retry_after), 5.0))
                    continue
            except TelegramBadRequest:
                if use_images:
                    use_images = False
                    continue
                return None
            except Exception:
                return None
        return None


media_service = MediaService()
