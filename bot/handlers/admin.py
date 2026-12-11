"""Full interactive /admin control center, /settings, /set, /health live ticker & backups."""

from __future__ import annotations

import asyncio
import gc
import time
from copy import deepcopy
from typing import Any

import psutil
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.services.economy_service import economy_service
from bot.services.media_service import media_service
from bot.services.table_service import table_service
from config import DEFAULT_SETTINGS, config
from database.json_manager import db
from game_engine.card_renderer import clear_idle_render_caches

router = Router(name="admin")

_HEALTH_MONITORS: dict[int, asyncio.Task[Any]] = {}
# admin_user_id -> ("set_val", key) | ("search_player", "") | ("broadcast", target) | ("chips_add", target_uid)
_ADMIN_INPUT_WAIT: dict[int, tuple[str, str]] = {}

SETTINGS_TABS: dict[str, list[str]] = {
    "modes": [
        "bot_enabled",
        "maintenance_mode",
        "tables_enabled",
        "bot_ai_enabled",
        "sideshow_enabled",
        "allow_blind_show",
        "allow_custom_boot",
        "allow_seed_pot",
        "auto_delete_old_tables",
        "christmas_theme",
        "action_classic_deal",
        "daily_reminder_enabled",
    ],
    "rules": [
        "default_boot",
        "min_boot",
        "max_boot",
        "max_chaal_multiplier",
        "pot_limit_multiplier",
        "max_blind_rounds",
        "turn_timeout_seconds",
        "lobby_countdown_seconds",
        "daily_bonus_chips",
    ],
    "antispam": [
        "antispam_enabled",
        "rate_limit_seconds",
        "heavy_cmd_cooldown",
        "flood_count",
    ],
    "media": [
        "media_images_enabled",
        "card_render_quality",
        "ram_soft_watermark_mb",
        "max_backup_copies",
        "backup_interval_minutes",
    ],
}


def _parse_value(raw: str, current: Any) -> Any:
    low = raw.strip().lower()
    if isinstance(current, bool):
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
        raise ValueError("Expected boolean (true/false)")
    if isinstance(current, int):
        return int(raw.strip())
    if isinstance(current, float):
        return float(raw.strip())
    return raw.strip()


def _admin_home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔘 Modes", callback_data="adm:tab:modes"),
                InlineKeyboardButton(text="🃏 Table Rules", callback_data="adm:tab:rules"),
            ],
            [
                InlineKeyboardButton(text="🛡️ Anti-Spam", callback_data="adm:tab:antispam"),
                InlineKeyboardButton(text="🎬 Media & RAM", callback_data="adm:tab:media"),
            ],
            [
                InlineKeyboardButton(text="👥 Players", callback_data="adm:players:0"),
                InlineKeyboardButton(text="🃏 Live Tables", callback_data="adm:tables"),
            ],
            [
                InlineKeyboardButton(text="📢 Broadcast", callback_data="adm:broadcast"),
                InlineKeyboardButton(text="📈 Telemetry & Backups", callback_data="adm:telemetry"),
            ],
        ]
    )


def _settings_tab_kb(tab: str, settings: dict[str, Any]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for key in SETTINGS_TABS[tab]:
        val = settings.get(key, DEFAULT_SETTINGS.get(key))
        if isinstance(val, bool):
            icon = "✅" if val else "❌"
            rows.append([InlineKeyboardButton(text=f"{icon} {key}", callback_data=f"adm:toggle:{tab}:{key}")])
        else:
            rows.append([InlineKeyboardButton(text=f"✏️ {key}: {val}", callback_data=f"adm:edit:{tab}:{key}")])
    rows.append(
        [
            InlineKeyboardButton(text="↺ Reset Defaults", callback_data=f"adm:reset:{tab}"),
            InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_health_box() -> str:
    proc = psutil.Process()
    rss_mb = proc.memory_info().rss / (1024 * 1024)
    cpu_pct = proc.cpu_percent(interval=None)
    sys_mem = psutil.virtual_memory()
    tables = len(table_service.tables)
    return (
        "╔══════════════════════════════╗\n"
        "║   🚀 TEEN PATTI SYSTEM HEALTH  ║\n"
        "╠══════════════════════════════╣\n"
        f"║ 🧠 Bot RAM : {rss_mb:6.1f} MB       ║\n"
        f"║ ⚙️ Bot CPU : {cpu_pct:6.1f} %        ║\n"
        f"║ 💾 Sys RAM : {sys_mem.percent:6.1f} %        ║\n"
        f"║ 🃏 Tables  : {tables:6d} active   ║\n"
        "╚══════════════════════════════╝"
    )


@router.message(Command("admin", "settings"))
async def cmd_admin(message: Message, is_admin: bool = False) -> None:
    if not is_admin:
        await message.answer("🚫 Admin access required.")
        return
    await message.answer(
        "🛠️ <b>Teen Patti Admin Control Center</b>\nSelect a panel below:",
        parse_mode="HTML",
        reply_markup=_admin_home_kb(),
    )


@router.message(Command("set"))
async def cmd_set(message: Message, is_admin: bool = False, is_owner: bool = False) -> None:
    if not is_admin or not message.text or not message.from_user:
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Usage: <code>/set &lt;key&gt; &lt;value&gt;</code>", parse_mode="HTML")
        return
    key, raw_val = parts[1], parts[2]
    if key == "bot_enabled" and not is_owner:
        await message.answer("🚫 Only Owner can toggle bot_enabled.")
        return
    settings = await db.get_settings()
    if key not in DEFAULT_SETTINGS and key not in settings:
        await message.answer(f"❌ Unknown setting: <code>{key}</code>", parse_mode="HTML")
        return
    try:
        parsed = _parse_value(raw_val, settings.get(key, DEFAULT_SETTINGS.get(key)))
    except ValueError as e:
        await message.answer(f"❌ Invalid value: {e}")
        return
    await db.update_setting(key, parsed)
    await db.append_audit(message.from_user.id, "set_setting", f"{key}={parsed}")
    await message.answer(f"✅ Updated <code>{key}</code> = <code>{parsed}</code>", parse_mode="HTML")


@router.message(Command("systemstats"))
async def cmd_systemstats(message: Message, is_admin: bool = False) -> None:
    if not is_admin:
        return
    users = await db.load("users")
    groups = await db.load("known_groups")
    box = _format_health_box()
    await message.answer(
        f"<pre>{box}</pre>\n👥 Users: <b>{len(users)}</b>  •  💬 Groups: <b>{len(groups)}</b>",
        parse_mode="HTML",
    )


@router.message(Command("health"))
async def cmd_health(message: Message, bot: Bot, is_admin: bool = False) -> None:
    if not is_admin:
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🛑 Stop Monitoring", callback_data="adm:stop_health")]]
    )
    sent = await message.answer(f"<pre>{_format_health_box()}</pre>", parse_mode="HTML", reply_markup=kb)

    old = _HEALTH_MONITORS.pop(sent.chat.id, None)
    if old and not old.done():
        old.cancel()

    async def _ticker() -> None:
        try:
            for _ in range(40):
                await asyncio.sleep(0.5)
                try:
                    await bot.edit_message_text(
                        chat_id=sent.chat.id,
                        message_id=sent.message_id,
                        text=f"<pre>{_format_health_box()}</pre>",
                        parse_mode="HTML",
                        reply_markup=kb,
                    )
                except TelegramRetryAfter as e:
                    await asyncio.sleep(float(e.retry_after))
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    _HEALTH_MONITORS[sent.chat.id] = asyncio.create_task(_ticker())


@router.message(Command("messege_push"))
async def cmd_message_push(message: Message, bot: Bot, is_admin: bool = False) -> None:
    if not is_admin or not message.text:
        return
    text = message.text.partition(" ")[2].strip()
    if not text:
        await message.answer("Usage: <code>/messege_push &lt;HTML message&gt;</code>", parse_mode="HTML")
        return
    sent_ok = await _broadcast_text(bot, text, scope="all")
    await message.answer(f"📢 Broadcast delivered to <b>{sent_ok}</b> chats.", parse_mode="HTML")


async def _broadcast_text(bot: Bot, text: str, scope: str = "all") -> int:
    count = 0
    if scope in ("all", "dms"):
        users = await db.load("users")
        for uid in list(users.keys()):
            try:
                await bot.send_message(int(uid), text, parse_mode="HTML")
                count += 1
            except Exception:
                pass
    if scope in ("all", "groups"):
        groups = await db.load("known_groups")
        for gid in list(groups.keys()):
            try:
                await bot.send_message(int(gid), text, parse_mode="HTML")
                count += 1
            except Exception:
                pass
    return count


@router.callback_query(F.data.startswith("adm:"))
async def cb_admin(call: CallbackQuery, bot: Bot, is_admin: bool = False, is_owner: bool = False) -> None:
    if not is_admin or not call.message or not call.from_user:
        await call.answer("🚫 Admin access required.", show_alert=True)
        return

    parts = call.data.split(":")
    action = parts[1]

    if action == "stop_health":
        task = _HEALTH_MONITORS.pop(call.message.chat.id, None)
        if task and not task.done():
            task.cancel()
        await call.message.edit_reply_markup(reply_markup=None)
        await call.answer("Monitoring stopped.")
        return

    if action == "home":
        await call.message.edit_text(
            "🛠️ <b>Teen Patti Admin Control Center</b>\nSelect a panel below:",
            parse_mode="HTML",
            reply_markup=_admin_home_kb(),
        )
        await call.answer()
        return

    if action == "tab":
        tab = parts[2]
        settings = await db.get_settings()
        await call.message.edit_text(
            f"⚙️ <b>Settings — {tab.upper()}</b>",
            parse_mode="HTML",
            reply_markup=_settings_tab_kb(tab, settings),
        )
        await call.answer()
        return

    if action == "toggle":
        tab, key = parts[2], parts[3]
        if key == "bot_enabled" and not is_owner:
            await call.answer("🚫 Only Owner can toggle bot_enabled.", show_alert=True)
            return
        settings = await db.get_settings()
        new_val = not bool(settings.get(key, False))
        await db.update_setting(key, new_val)
        await db.append_audit(call.from_user.id, "toggle", f"{key}={new_val}")
        settings = await db.get_settings()
        await call.message.edit_reply_markup(reply_markup=_settings_tab_kb(tab, settings))
        await call.answer(f"{key}: {new_val}")
        return

    if action == "edit":
        tab, key = parts[2], parts[3]
        _ADMIN_INPUT_WAIT[call.from_user.id] = ("set_val", f"{tab}:{key}")
        await call.message.answer(f"✏️ Reply with new value for <code>{key}</code>:", parse_mode="HTML")
        await call.answer()
        return

    if action == "reset":
        tab = parts[2]
        settings = await db.get_settings()
        for key in SETTINGS_TABS[tab]:
            settings[key] = deepcopy(DEFAULT_SETTINGS[key])
        await db.save("settings", settings)
        await call.message.edit_reply_markup(reply_markup=_settings_tab_kb(tab, settings))
        await call.answer("Reset tab to defaults!")
        return

    if action == "players":
        page = int(parts[2])
        users = await db.load("users")
        wallets = await db.load("wallets")
        uids = sorted(users.keys())
        per_page = 6
        slice_ids = uids[page * per_page : (page + 1) * per_page]
        rows = [
            [
                InlineKeyboardButton(
                    text=f"{users[u].get('display_name', u)[:16]} ({int(wallets.get(u, 0) or 0):,} 🪙)",
                    callback_data=f"adm:player:{u}",
                )
            ]
            for u in slice_ids
        ]
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"adm:players:{page - 1}"))
        nav.append(InlineKeyboardButton(text="🔍 Search", callback_data="adm:psearch"))
        if (page + 1) * per_page < len(uids):
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"adm:players:{page + 1}"))
        rows.append(nav)
        rows.append([InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home")])
        await call.message.edit_text(
            f"👥 <b>Players ({len(uids)} total)</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        await call.answer()
        return

    if action == "psearch":
        _ADMIN_INPUT_WAIT[call.from_user.id] = ("search_player", "")
        await call.message.answer("🔍 Reply with `@username` or numeric `user_id`:")
        await call.answer()
        return

    if action == "player":
        target_uid = int(parts[2])
        info = await economy_service.ensure_user(target_uid)
        admins = await db.load("admins")
        is_banned = target_uid in admins.get("banned_ids", [])
        is_adm = target_uid in admins.get("admin_ids", [])
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="➕ Add 10k Chips", callback_data=f"adm:p_add10k:{target_uid}"),
                    InlineKeyboardButton(text="✏️ Custom Chips", callback_data=f"adm:p_chips:{target_uid}"),
                ],
                [
                    InlineKeyboardButton(
                        text="✅ Unban" if is_banned else "🚫 Ban",
                        callback_data=f"adm:p_ban:{target_uid}",
                    ),
                    InlineKeyboardButton(
                        text="⬇️ Revoke Admin" if is_adm else "⬆️ Make Admin",
                        callback_data=f"adm:p_adm:{target_uid}",
                    ),
                ],
                [
                    InlineKeyboardButton(text="🔄 Reset Stats", callback_data=f"adm:p_rstat:{target_uid}"),
                    InlineKeyboardButton(text="⬅️ Back", callback_data="adm:players:0"),
                ],
            ]
        )
        u = info["user"]
        await call.message.edit_text(
            f"👤 <b>{u.get('display_name')}</b> (<code>{target_uid}</code>)\n"
            f"🪙 Chips: <b>{info['chips']:,}</b>  •  Banned: <b>{is_banned}</b>  •  Admin: <b>{is_adm}</b>",
            parse_mode="HTML",
            reply_markup=kb,
        )
        await call.answer()
        return

    if action == "p_add10k":
        tuid = int(parts[2])
        bal = await economy_service.add_chips(tuid, 10000)
        await call.answer(f"Added 10,000! Balance: {bal:,}", show_alert=True)
        return

    if action == "p_chips":
        _ADMIN_INPUT_WAIT[call.from_user.id] = ("chips_set", parts[2])
        await call.message.answer("✏️ Reply with new chip balance for this player:")
        await call.answer()
        return

    if action == "p_ban":
        tuid = int(parts[2])
        admins = await db.load("admins")
        banned = set(admins.get("banned_ids", []))
        if tuid in banned:
            banned.remove(tuid)
        else:
            banned.add(tuid)
        admins["banned_ids"] = sorted(banned)
        await db.save("admins", admins)
        await call.answer("Updated ban status!", show_alert=True)
        return

    if action == "p_adm":
        if not is_owner:
            await call.answer("🚫 Only Owner can grant/revoke admins.", show_alert=True)
            return
        tuid = int(parts[2])
        admins = await db.load("admins")
        adm_set = set(admins.get("admin_ids", []))
        if tuid in adm_set and tuid not in config.owner_ids:
            adm_set.remove(tuid)
        else:
            adm_set.add(tuid)
        admins["admin_ids"] = sorted(adm_set)
        await db.save("admins", admins)
        await call.answer("Updated admin role!", show_alert=True)
        return

    if action == "p_rstat":
        tuid = int(parts[2])
        stats = await db.load("statistics")
        stats[str(tuid)] = {
            "games_played": 0,
            "games_won": 0,
            "biggest_pot": 0,
            "trails_hit": 0,
            "net_profit": 0,
            "history": [],
        }
        await db.save("statistics", stats)
        await call.answer("Stats reset!", show_alert=True)
        return

    if action == "tables":
        active = list(table_service.tables.values())
        if not active:
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home")]])
            await call.message.edit_text("🃏 No live tables running right now.", reply_markup=kb)
            await call.answer()
            return
        rows = [
            [
                InlineKeyboardButton(
                    text=f"❌ Cancel {t.table_id} (Pot {t.pot:,}, {len(t.seats)}p)",
                    callback_data=f"adm:ktable:{t.table_id}",
                )
            ]
            for t in active
        ]
        rows.append([InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home")])
        await call.message.edit_text(
            f"🃏 <b>Live Tables ({len(active)})</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        await call.answer()
        return

    if action == "ktable":
        tid = parts[2]
        await table_service.cancel_and_refund(tid)
        await call.answer("Table cancelled & refunded!", show_alert=True)
        return

    if action == "broadcast":
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🌐 All Chats", callback_data="adm:bc:all")],
                [
                    InlineKeyboardButton(text="👤 DMs Only", callback_data="adm:bc:dms"),
                    InlineKeyboardButton(text="💬 Groups Only", callback_data="adm:bc:groups"),
                ],
                [InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home")],
            ]
        )
        await call.message.edit_text("📢 <b>Select Broadcast Target:</b>", parse_mode="HTML", reply_markup=kb)
        await call.answer()
        return

    if action == "bc":
        _ADMIN_INPUT_WAIT[call.from_user.id] = ("broadcast", parts[2])
        await call.message.answer(f"📢 Reply with your HTML broadcast message for <b>{parts[2]}</b>:", parse_mode="HTML")
        await call.answer()
        return

    if action == "telemetry":
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🧹 Free RAM Now", callback_data="adm:freeram"),
                    InlineKeyboardButton(text="💾 Snapshot Backup", callback_data="adm:backup"),
                ],
                [
                    InlineKeyboardButton(text="📤 Export DB .json", callback_data="adm:export"),
                    InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home"),
                ],
            ]
        )
        await call.message.edit_text(
            f"<pre>{_format_health_box()}</pre>",
            parse_mode="HTML",
            reply_markup=kb,
        )
        await call.answer()
        return

    if action == "freeram":
        c1 = db.evict_cold_tables(max_idle_seconds=0.0)
        c2 = clear_idle_render_caches(max_idle_seconds=0.0)
        c3 = media_service.clear_all()
        gc.collect()
        await call.answer(f"Freed RAM! Evicted {c1} tables, {c2} render caches, {c3} avatars.", show_alert=True)
        return

    if action == "backup":
        settings = await db.get_settings()
        dest = await db.create_backup(max_copies=int(settings.get("max_backup_copies", 5)))
        await call.answer(f"Backup saved: {dest.name}", show_alert=True)
        return

    if action == "export":
        raw = await db.export_all_json()
        doc = BufferedInputFile(raw, filename=f"teenpatti_db_{int(time.time())}.json")
        await bot.send_document(call.message.chat.id, doc, caption="📦 Full Teen Patti JSON DB Export")
        await call.answer("Exported!")
        return


@router.message(lambda m: m.from_user is not None and m.from_user.id in _ADMIN_INPUT_WAIT and bool(m.text and not m.text.startswith("/")))
async def handle_admin_reply_input(message: Message, bot: Bot) -> None:
    if not message.from_user or not message.text:
        return
    uid = message.from_user.id
    kind, extra = _ADMIN_INPUT_WAIT.pop(uid)
    txt = message.text.strip()

    if kind == "set_val":
        _tab, key = extra.split(":", 1)
        settings = await db.get_settings()
        try:
            parsed = _parse_value(txt, settings.get(key, DEFAULT_SETTINGS.get(key)))
        except ValueError as e:
            await message.answer(f"❌ {e}")
            return
        await db.update_setting(key, parsed)
        await message.answer(f"✅ Updated <code>{key}</code> = <code>{parsed}</code>", parse_mode="HTML")
    elif kind == "search_player":
        found = await economy_service.find_user_by_query(txt)
        if not found:
            await message.answer("❌ Player not found.")
            return
        tuid = int(found["user_id"])
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Open Player Panel", callback_data=f"adm:player:{tuid}")]]
        )
        await message.answer(f"👤 Found: <b>{found.get('display_name')}</b> (<code>{tuid}</code>)", parse_mode="HTML", reply_markup=kb)
    elif kind == "chips_set":
        if not txt.isdigit():
            await message.answer("❌ Expected numeric chip amount.")
            return
        bal = await economy_service.set_chips(int(extra), int(txt))
        await message.answer(f"✅ Set balance to <code>{bal:,}</code> chips.", parse_mode="HTML")
    elif kind == "broadcast":
        cnt = await _broadcast_text(bot, txt, scope=extra)
        await message.answer(f"📢 Delivered to <b>{cnt}</b> chats.", parse_mode="HTML")
