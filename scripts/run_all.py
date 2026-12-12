"""Production runner: aiogram v3 + zero-bloat aiohttp /health & webhook server + memory_cleanup_worker."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import orjson
import psutil
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    BufferedInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from aiohttp import web

from bot.handlers import get_main_router
from bot.middlewares import AuthMiddleware, RateLimitMiddleware
from bot.services.media_service import media_service
from bot.services.table_service import table_service
from config import config
from database.json_manager import db
from game_engine.card_renderer import clear_idle_render_caches

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("teenpatti.runner")

_START_TIME = time.time()


def _orjson_response(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.Response(
        body=orjson.dumps(payload),
        status=status,
        content_type="application/json",
    )


def build_web_app(
    bot: Bot | None = None,
    dp: Dispatcher | None = None,
    webhook_secret: str | None = None,
) -> web.Application:
    """Create lightweight aiohttp web app for /, /health, and /telegram/webhook."""
    app = web.Application()
    _bg_updates: set[asyncio.Task[Any]] = set()
    secret = webhook_secret if webhook_secret is not None else config.webhook_secret

    async def handle_root(_request: web.Request) -> web.Response:
        return _orjson_response(
            {
                "status": "ok",
                "service": "teenpatti-telegram-bot",
                "uptime_s": int(time.time() - _START_TIME),
            }
        )

    async def handle_health(_request: web.Request) -> web.Response:
        proc = psutil.Process()
        rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
        cpu_pct = round(proc.cpu_percent(interval=None), 2)
        return _orjson_response(
            {
                "status": "healthy",
                "ram_mb": rss_mb,
                "cpu_percent": cpu_pct,
                "active_tables": len(table_service.tables),
                "uptime_s": int(time.time() - _START_TIME),
            }
        )

    async def handle_webhook(request: web.Request) -> web.Response:
        if bot is None or dp is None:
            return _orjson_response({"error": "bot not configured"}, status=503)
        token_hdr = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if secret and token_hdr != secret:
            return _orjson_response({"error": "forbidden"}, status=403)
        raw = await request.read()
        data = orjson.loads(raw)
        update = Update.model_validate(data, context={"bot": bot})

        # Reply to Telegram instantly; handle the update in the background so slow
        # handlers never make Telegram wait, retry, or queue up button taps.
        async def _process() -> None:
            try:
                await dp.feed_update(bot, update)
            except Exception:
                logger.exception("Update handling failed")

        task = asyncio.create_task(_process())
        _bg_updates.add(task)
        task.add_done_callback(_bg_updates.discard)
        return _orjson_response({"ok": True})

    app.router.add_get("/", handle_root)
    app.router.add_get("/health", handle_health)
    app.router.add_post(config.webhook_path, handle_webhook)
    return app


async def memory_cleanup_worker(rate_limiter: RateLimitMiddleware, bot: Bot | None = None) -> None:
    """Background worker that evicts cold caches, runs GC, and sends scheduled backups."""
    proc = psutil.Process()
    last_backup_ts = time.monotonic()
    while True:
        try:
            await asyncio.sleep(30)
            settings = await db.get_settings()
            watermark_mb = float(settings.get("ram_soft_watermark_mb", config.ram_soft_watermark_mb))
            rss_mb = proc.memory_info().rss / (1024 * 1024)

            db.evict_cold_tables(max_idle_seconds=180.0)
            media_service.prune_avatars()
            rate_limiter.prune(max_age=120.0)
            clear_idle_render_caches(max_idle_seconds=45.0)
            await db.clear_finished_tables()

            # 12+ AM IST daily bonus reminder to all known groups
            if bot is not None and settings.get("daily_reminder_enabled", True):
                now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
                today_str = now_ist.strftime("%Y-%m-%d")
                if now_ist.hour == 0 and now_ist.minute >= 1 and settings.get("last_daily_reminder_date") != today_str:
                    await db.update_setting("last_daily_reminder_date", today_str)
                    groups = await db.load("known_groups")
                    bonus = int(settings.get("daily_bonus_chips", 2500))
                    kb = InlineKeyboardMarkup(
                        inline_keyboard=[[InlineKeyboardButton(text="🎁 Claim Daily Bonus", callback_data="quick:daily")]]
                    )
                    msg_txt = (
                        "🎁 <b>Daily Chip Bonus is Ready!</b>\n\n"
                        f"🪙 Use /daily (or tap below) to claim <b>{bonus:,}+</b> free chips "
                        "(plus up to <b>+60%</b> 7-day streak bonus)!\n"
                        "🃏 Ready to play? Tap /start in this group!"
                    )
                    for gid in list(groups.keys()):
                        with contextlib.suppress(Exception):
                            await bot.send_message(int(gid), msg_txt, parse_mode="HTML", reply_markup=kb)

            # Scheduled snapshot + Owner DM .json backup
            interval_s = max(5, int(settings.get("backup_interval_minutes", 60))) * 60
            if bot is not None and (time.monotonic() - last_backup_ts) >= interval_s:
                last_backup_ts = time.monotonic()
                await db.create_backup(max_copies=int(settings.get("max_backup_copies", 5)))
                if config.owner_ids:
                    raw = await db.export_all_json()
                    doc = BufferedInputFile(raw, filename=f"teenpatti_auto_backup_{int(time.time())}.json")
                    for oid in config.owner_ids:
                        with contextlib.suppress(Exception):
                            await bot.send_document(oid, doc, caption="📦 Scheduled Teen Patti DB Backup")

            if rss_mb >= watermark_mb or len(table_service.tables) == 0:
                gc.collect()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("memory_cleanup_worker error: %s", exc)


async def register_bot_commands(bot: Bot) -> None:
    """Register Telegram slash-command menu for all users and owners."""
    public_cmds = [
        BotCommand(command="start", description="Start Game, Select Mode & Boot Hub"),
        BotCommand(command="play_bot", description="Play vs Smart Bot AI (1-4 bots)"),
        BotCommand(command="tournament", description="Host a Sit-n-Go Tournament"),
        BotCommand(command="cancel", description="Cancel active table & refund pot"),
        BotCommand(command="reload", description="Reload a stuck table"),
        BotCommand(command="daily", description="Claim 24h bonus or rescue chips"),
        BotCommand(command="wallet", description="Check chip balance"),
        BotCommand(command="gift", description="Gift chips to another player"),
        BotCommand(command="card", description="View your Casino Career Card"),
        BotCommand(command="profile", description="View player profile & stats"),
        BotCommand(command="history", description="View your last 10 rounds"),
        BotCommand(command="leaderboard", description="Top 10 richest players"),
        BotCommand(command="guide", description="Full gameplay guide for all modes"),
        BotCommand(command="spin", description="Free Lucky Spin (every 24h)"),
        BotCommand(command="badges", description="Your achievements & badges"),
        BotCommand(command="vs", description="Head-to-head record vs a friend"),
        BotCommand(command="rules", description="5-page Teen Patti rulebook"),
        BotCommand(command="help", description="List bot commands"),
    ]
    await bot.set_my_commands(public_cmds, scope=BotCommandScopeDefault())

    admin_cmds = public_cmds + [
        BotCommand(command="admin", description="Open Admin Control Center"),
        BotCommand(command="settings", description="Bot settings & rules"),
        BotCommand(command="health", description="Live RAM/CPU health monitor"),
        BotCommand(command="systemstats", description="System & user telemetry"),
    ]
    for oid in config.owner_ids:
        with contextlib.suppress(Exception):
            await bot.set_my_commands(admin_cmds, scope=BotCommandScopeChat(chat_id=oid))


async def main() -> None:
    if not config.bot_token:
        raise RuntimeError("BOT_TOKEN is not set. Configure .env or environment variables.")

    await db.init()

    session = AiohttpSession(limit=100, timeout=30)
    bot = Bot(token=config.bot_token, session=session)
    await register_bot_commands(bot)
    dp = Dispatcher()

    auth_mw = AuthMiddleware()
    rate_mw = RateLimitMiddleware()
    dp.message.middleware(auth_mw)
    dp.callback_query.middleware(auth_mw)
    dp.message.middleware(rate_mw)
    dp.callback_query.middleware(rate_mw)
    dp.include_router(get_main_router())

    app = build_web_app(bot=bot, dp=dp)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=config.port)
    await site.start()
    logger.info("HTTP /health server listening on port %s", config.port)

    cleanup_task = asyncio.create_task(memory_cleanup_worker(rate_mw, bot=bot))

    try:
        if config.should_use_webhook:
            wh_url = f"{config.webhook_url}{config.webhook_path}"
            await bot.set_webhook(url=wh_url, secret_token=config.webhook_secret, drop_pending_updates=True)
            logger.info("Webhook active at %s", wh_url)
            await asyncio.Event().wait()
        else:
            await bot.delete_webhook(drop_pending_updates=True)
            logger.info("Starting long-polling mode...")
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        cleanup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup_task
        await runner.cleanup()
        await bot.session.close()
        await db.close()


if __name__ == "__main__":
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
