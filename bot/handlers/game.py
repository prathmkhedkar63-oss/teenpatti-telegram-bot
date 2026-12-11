"""Teen Patti table setup, lobby, /play_bot, /cancel, and live gameplay callbacks."""

from __future__ import annotations

import contextlib

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.services.economy_service import economy_service
from bot.services.table_service import table_service
from database.json_manager import db
from game_engine.hand_evaluator import Variation
from game_engine.table_engine import TableConfig, TableState

router = Router(name="game")

VARIATIONS: tuple[Variation, ...] = ("classic", "muflis", "ak47", "hukam")

# (chat_id, user_id) -> "boot" | "seed"
_CUSTOM_INPUT_WAIT: dict[tuple[int, int], str] = {}


def _config_keyboard(cfg: TableConfig, allow_custom_boot: bool, allow_seed_pot: bool) -> InlineKeyboardMarkup:
    boot_presets = [50, 100, 500, 1000, 5000]
    row_boot = [
        InlineKeyboardButton(
            text=("✅ " if cfg.boot_amount == b else "") + f"🪙 {b:,}",
            callback_data=f"cfg:boot:{b}",
        )
        for b in boot_presets[:3]
    ]
    row_boot2 = [
        InlineKeyboardButton(
            text=("✅ " if cfg.boot_amount == b else "") + f"💎 {b:,}",
            callback_data=f"cfg:boot:{b}",
        )
        for b in boot_presets[3:]
    ]
    if allow_custom_boot:
        row_boot2.append(InlineKeyboardButton(text="✏️ Custom Boot", callback_data="cfg:custom:boot"))

    rows = [row_boot, row_boot2]

    if allow_seed_pot:
        seed_row = [
            InlineKeyboardButton(
                text=("✅ " if cfg.seed_pot == sp else "") + f"+{sp:,} Seed",
                callback_data=f"cfg:seed:{sp}",
            )
            for sp in (0, 500, 2000)
        ]
        seed_row.append(InlineKeyboardButton(text="✏️ Custom", callback_data="cfg:custom:seed"))
        rows.append(seed_row)

    var_row = [
        InlineKeyboardButton(
            text=("✅ " if cfg.variation == v else "") + v.upper(),
            callback_data=f"cfg:var:{v}",
        )
        for v in VARIATIONS
    ]
    rows.append(var_row)

    pl_row = [
        InlineKeyboardButton(
            text=("✅ " if cfg.pot_limit_multiplier == m else "") + ("∞ No Limit" if m == 0 else f"{m}× Limit"),
            callback_data=f"cfg:pl:{m}",
        )
        for m in (64, 128, 256, 0)
    ]
    rows.append(pl_row)
    rows.append(
        [
            InlineKeyboardButton(text="🚀 Open Lobby", callback_data="cfg:open"),
            InlineKeyboardButton(text="❌ Cancel", callback_data="cfg:abort"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _config_text(cfg: TableConfig) -> str:
    pl_txt = "No Limit" if cfg.pot_limit_multiplier == 0 else f"{cfg.pot_limit:,} ({cfg.pot_limit_multiplier}×)"
    return (
        "⚙️ <b>Teen Patti Table Configurator</b>\n\n"
        f"• <b>Boot / Ante:</b> <code>{cfg.boot_amount:,}</code> 🪙\n"
        f"• <b>Creator Seed Pot:</b> <code>+{cfg.seed_pot:,}</code> 🪙\n"
        f"• <b>Variation:</b> <code>{cfg.variation.upper()}</code>\n"
        f"• <b>Max Chaal:</b> <code>{cfg.max_chaal:,}</code> ({cfg.max_chaal_multiplier}×)\n"
        f"• <b>Pot Limit:</b> <code>{pl_txt}</code>\n"
        f"• <b>Max Blind Rounds:</b> <code>{cfg.max_blind_rounds or 'Unlimited'}</code>"
    )


async def _build_default_config(boot_override: int | None = None, var_override: str | None = None) -> TableConfig:
    settings = await db.get_settings()
    min_b = int(settings.get("min_boot", 10))
    max_b = int(settings.get("max_boot", 50000))
    boot = boot_override if boot_override is not None else int(settings.get("default_boot", 100))
    boot = max(min_b, min(max_b, boot))
    var: Variation = var_override if var_override in VARIATIONS else "classic"  # type: ignore[assignment]
    return TableConfig(
        boot_amount=boot,
        seed_pot=0,
        variation=var,
        max_chaal_multiplier=int(settings.get("max_chaal_multiplier", 32)),
        pot_limit_multiplier=int(settings.get("pot_limit_multiplier", 128)),
        max_blind_rounds=int(settings.get("max_blind_rounds", 4)),
        turn_timeout_seconds=int(settings.get("turn_timeout_seconds", 45)),
        sideshow_enabled=bool(settings.get("sideshow_enabled", True)),
        allow_blind_show=bool(settings.get("allow_blind_show", False)),
        action_classic_deal=bool(settings.get("action_classic_deal", True)),
    )


async def _open_lobby_message(bot: Bot, chat_id: int, creator_id: int, username: str, display_name: str, cfg: TableConfig) -> None:
    if table_service.get_table_by_chat(chat_id) is not None:
        await bot.send_message(chat_id, "⚠️ A Teen Patti table is already active in this chat. Use /cancel first.")
        return

    chips = await economy_service.get_chips(creator_id)
    table = TableState.create(chat_id=chat_id, creator_id=creator_id, config=cfg)
    try:
        table.join_seat(creator_id, username, display_name, chips)
    except ValueError as e:
        await bot.send_message(chat_id, f"❌ Cannot open lobby: {e}")
        return

    table_service.tables[table.table_id] = table
    table_service.chat_to_table[chat_id] = table.table_id
    await table_service.sync_active_db(table)

    settings = await db.get_settings()
    countdown = int(settings.get("lobby_countdown_seconds", 30))
    msg = await bot.send_message(
        chat_id,
        table_service.lobby_text(table),
        parse_mode="HTML",
        reply_markup=table_service.lobby_keyboard(table),
    )
    table.message_id = msg.message_id
    await table_service.start_lobby_countdown(bot, table, countdown)


@router.message(Command("teenpatti"))
async def cmd_teenpatti(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    settings = await db.get_settings()
    if not settings.get("tables_enabled", True):
        await message.answer("🚫 Teen Patti tables are currently disabled by an admin.")
        return
    if table_service.get_table_by_chat(message.chat.id) is not None:
        await message.answer("⚠️ A table is already running in this chat. Use /cancel to close it.")
        return

    u = message.from_user
    await economy_service.ensure_user(u.id, username=u.username or "", display_name=u.full_name)

    if not await table_service.ensure_dm_open(bot, u.id):
        me = await bot.get_me()
        await message.answer(
            f"🔒 <b>{u.full_name}</b>, please start me in DM first so I can send your secret cards!\n"
            f"👉 <a href='https://t.me/{me.username}?start=dm'>Open Bot DM</a>",
            parse_mode="HTML",
        )
        return

    parts = (message.text or "").split()[1:]
    boot_arg: int | None = None
    var_arg: str | None = None
    for p in parts:
        if p.isdigit():
            boot_arg = int(p)
        elif p.lower() in VARIATIONS:
            var_arg = p.lower()

    cfg = await _build_default_config(boot_arg, var_arg)
    if boot_arg is not None or var_arg is not None:
        await _open_lobby_message(bot, message.chat.id, u.id, u.username or "", u.full_name, cfg)
        return

    table_service.pending_configs[(message.chat.id, u.id)] = cfg
    kb = _config_keyboard(
        cfg,
        allow_custom_boot=bool(settings.get("allow_custom_boot", True)),
        allow_seed_pot=bool(settings.get("allow_seed_pot", True)),
    )
    await message.answer(_config_text(cfg), parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("cfg:"))
async def cb_config(call: CallbackQuery, bot: Bot) -> None:
    if not call.from_user or not call.message:
        return
    key = (call.message.chat.id, call.from_user.id)
    cfg = table_service.pending_configs.get(key)
    if cfg is None:
        await call.answer("⚠️ Only the table creator can configure this.", show_alert=True)
        return

    parts = call.data.split(":")
    action = parts[1]
    settings = await db.get_settings()

    if action == "abort":
        table_service.pending_configs.pop(key, None)
        await call.message.edit_text("❌ Table setup cancelled.")
        await call.answer()
        return

    if action == "open":
        table_service.pending_configs.pop(key, None)
        with contextlib.suppress(TelegramBadRequest):
            await call.message.delete()
        await _open_lobby_message(
            bot,
            call.message.chat.id,
            call.from_user.id,
            call.from_user.username or "",
            call.from_user.full_name,
            cfg,
        )
        await call.answer("Lobby opened!")
        return

    if action == "boot":
        cfg.boot_amount = int(parts[2])
    elif action == "seed":
        cfg.seed_pot = int(parts[2])
    elif action == "var":
        cfg.variation = parts[2]  # type: ignore[assignment]
    elif action == "pl":
        cfg.pot_limit_multiplier = int(parts[2])
    elif action == "custom":
        _CUSTOM_INPUT_WAIT[key] = parts[2]
        await call.message.answer(
            f"✏️ Reply with your custom <b>{parts[2].upper()}</b> chip amount (number):",
            parse_mode="HTML",
        )
        await call.answer()
        return

    kb = _config_keyboard(
        cfg,
        allow_custom_boot=bool(settings.get("allow_custom_boot", True)),
        allow_seed_pot=bool(settings.get("allow_seed_pot", True)),
    )
    await call.message.edit_text(_config_text(cfg), parse_mode="HTML", reply_markup=kb)
    await call.answer()


@router.message(lambda m: m.from_user is not None and (m.chat.id, m.from_user.id) in _CUSTOM_INPUT_WAIT and bool(m.text and not m.text.startswith("/") and m.text.strip().isdigit()))
async def handle_custom_cfg_input(message: Message) -> None:
    if not message.from_user or not message.text:
        return
    key = (message.chat.id, message.from_user.id)
    field_name = _CUSTOM_INPUT_WAIT.pop(key, None)
    cfg = table_service.pending_configs.get(key)
    if not field_name or not cfg:
        return

    val = int(message.text.strip())
    settings = await db.get_settings()
    if field_name == "boot":
        min_b, max_b = int(settings.get("min_boot", 10)), int(settings.get("max_boot", 50000))
        cfg.boot_amount = max(min_b, min(max_b, val))
    elif field_name == "seed":
        cfg.seed_pot = max(0, val)

    kb = _config_keyboard(
        cfg,
        allow_custom_boot=bool(settings.get("allow_custom_boot", True)),
        allow_seed_pot=bool(settings.get("allow_seed_pot", True)),
    )
    await message.answer(_config_text(cfg), parse_mode="HTML", reply_markup=kb)


async def _start_bot_match(
    bot: Bot,
    chat_id: int,
    user_id: int,
    username: str,
    display_name: str,
    boot: int | None,
    var: str | None,
    bot_count: int = 1,
) -> None:
    settings = await db.get_settings()
    if not settings.get("bot_ai_enabled", True):
        await bot.send_message(chat_id, "🤖 Smart Bot AI is currently disabled.")
        return
    if table_service.get_table_by_chat(chat_id) is not None:
        await bot.send_message(chat_id, "⚠️ A table is already active in this chat. Use /cancel first.")
        return
    if not await table_service.ensure_dm_open(bot, user_id):
        me = await bot.get_me()
        await bot.send_message(
            chat_id,
            f"🔒 Please <a href='https://t.me/{me.username}?start=dm'>open Bot DM</a> first so I can send your secret cards!",
            parse_mode="HTML",
        )
        return

    await economy_service.ensure_user(user_id, username=username, display_name=display_name)
    chips = await economy_service.get_chips(user_id)
    cfg = await _build_default_config(boot, var)
    table = TableState.create(chat_id=chat_id, creator_id=user_id, config=cfg)
    try:
        table.join_seat(user_id, username, display_name, chips, is_bot=False)
    except ValueError as e:
        await bot.send_message(chat_id, f"❌ {e}")
        return

    bot_profiles = [
        (-101, "AriaBot", "Aria"),
        (-102, "VikramBot", "Vikram"),
        (-103, "ZaraBot", "Zara"),
        (-104, "KabirBot", "Kabir"),
    ]
    bot_stack = max(chips, cfg.boot_amount * 50)
    for b_id, b_uname, b_name in bot_profiles[: max(1, min(4, bot_count))]:
        table.join_seat(b_id, b_uname, b_name, bot_stack, is_bot=True)

    table_service.tables[table.table_id] = table
    table_service.chat_to_table[chat_id] = table.table_id
    await table_service.begin_round(bot, table)


@router.message(Command("play_bot"))
async def cmd_play_bot(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split()[1:]
    boot_arg: int | None = None
    var_arg: str | None = None
    bot_count = 1
    for p in parts:
        if p.isdigit():
            val = int(p)
            if 1 <= val <= 4 and boot_arg is None and len(parts) >= 2:
                bot_count = val
            elif 2 <= val <= 4 and len(parts) == 1:
                bot_count = val
            else:
                boot_arg = val
        elif p.lower() in VARIATIONS:
            var_arg = p.lower()
    await _start_bot_match(
        bot,
        message.chat.id,
        message.from_user.id,
        message.from_user.username or "",
        message.from_user.full_name,
        boot_arg,
        var_arg,
        bot_count=bot_count,
    )


@router.message(Command("tournament"))
async def cmd_tournament(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    settings = await db.get_settings()
    if not settings.get("tables_enabled", True):
        await message.answer("🚫 Tables are currently disabled.")
        return
    if table_service.get_table_by_chat(message.chat.id) is not None:
        await message.answer("⚠️ A table is already running in this chat. Use /cancel first.")
        return
    u = message.from_user
    await economy_service.ensure_user(u.id, username=u.username or "", display_name=u.full_name)
    if not await table_service.ensure_dm_open(bot, u.id):
        me = await bot.get_me()
        await message.answer(
            f"🔒 <a href='https://t.me/{me.username}?start=dm'>Open Bot DM</a> first to join a Tournament!",
            parse_mode="HTML",
        )
        return

    parts = (message.text or "").split()[1:]
    buy_in = int(parts[0]) if (parts and parts[0].isdigit()) else 500
    cfg = await _build_default_config(boot_override=buy_in, var_override="classic")
    cfg.seed_pot = buy_in * 2
    tournaments = await db.load("tournaments")
    t_id = f"sng_{message.chat.id}_{int(message.date.timestamp())}"
    tournaments[t_id] = {
        "chat_id": message.chat.id,
        "host_id": u.id,
        "buy_in": buy_in,
        "status": "open",
    }
    await db.save("tournaments", tournaments)
    await message.answer(
        f"🏆 <b>SIT-N-GO TOURNAMENT LOBBY</b>\n"
        f"• Buy-in Boot: <b>{buy_in:,}</b> 🪙  •  Host Bonus Seed: <b>+{cfg.seed_pot:,}</b> 🪙",
        parse_mode="HTML",
    )
    await _open_lobby_message(bot, message.chat.id, u.id, u.username or "", u.full_name, cfg)


@router.callback_query(F.data == "quick:play_bot")
async def cb_quick_play_bot(call: CallbackQuery, bot: Bot) -> None:
    if not call.from_user or not call.message:
        return
    await call.answer()
    await _start_bot_match(
        bot,
        call.message.chat.id,
        call.from_user.id,
        call.from_user.username or "",
        call.from_user.full_name,
        None,
        None,
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, bot: Bot, is_admin: bool = False) -> None:
    if not message.from_user:
        return
    table = table_service.get_table_by_chat(message.chat.id)
    if table is None:
        await message.answer("ℹ️ No active Teen Patti table in this chat.")
        return

    allowed = is_admin or message.from_user.id == table.creator_id
    if not allowed and message.chat.type in ("group", "supergroup"):
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
            allowed = member.status in ("creator", "administrator")
        except Exception:
            allowed = False

    if not allowed:
        await message.answer("🚫 Only the table creator or an admin can cancel this table.")
        return

    await table_service.cancel_and_refund(table.table_id)
    await message.answer("🛑 Table cancelled and all active bets refunded.")


@router.callback_query(F.data.startswith("tp:"))
async def cb_gameplay(call: CallbackQuery, bot: Bot, is_admin: bool = False) -> None:
    if not call.from_user or not call.message:
        return
    parts = call.data.split(":")
    if len(parts) < 3:
        await call.answer()
        return

    action, tid = parts[1], parts[2]
    uid = call.from_user.id
    uname = call.from_user.username or ""
    dname = call.from_user.full_name

    if action == "rebet" and len(parts) >= 4:
        boot_v = int(parts[2])
        var_v = parts[3]
        await call.answer("Opening new lobby!")
        cfg = await _build_default_config(boot_override=boot_v, var_override=var_v)
        await _open_lobby_message(bot, call.message.chat.id, uid, uname, dname, cfg)
        return

    table = table_service.get_table(tid)
    if table is None:
        await call.answer("⚠️ This table has already finished.", show_alert=True)
        return

    async with table_service.get_lock(tid):
        await _handle_locked_table_action(call, bot, table, action, uid, uname, dname, is_admin)


async def _handle_locked_table_action(
    call: CallbackQuery,
    bot: Bot,
    table: TableState,
    action: str,
    uid: int,
    uname: str,
    dname: str,
    is_admin: bool,
) -> None:

    # Lobby actions
    if action == "join":
        await economy_service.ensure_user(uid, username=uname, display_name=dname)
        if not await table_service.ensure_dm_open(bot, uid):
            me = await bot.get_me()
            await call.answer("Open Bot DM (/start) first so I can send your cards!", show_alert=True)
            await call.message.answer(
                f"🔒 <b>{dname}</b>, tap <a href='https://t.me/{me.username}?start=dm'>here</a> and press Start, then Join again!",
                parse_mode="HTML",
            )
            return
        chips = await economy_service.get_chips(uid)
        try:
            table.join_seat(uid, uname, dname, chips)
        except ValueError as e:
            await call.answer(str(e), show_alert=True)
            return
        await table_service.sync_active_db(table)
        with contextlib.suppress(TelegramBadRequest):
            await call.message.edit_text(
                table_service.lobby_text(table),
                parse_mode="HTML",
                reply_markup=table_service.lobby_keyboard(table),
            )
        await call.answer("Joined table!")
        return

    if action == "leave":
        try:
            removed = table.leave_seat(uid)
        except ValueError as e:
            await call.answer(str(e), show_alert=True)
            return
        if removed is None:
            await call.answer("You are not seated.", show_alert=True)
            return
        if len(table.seats) == 0:
            await table_service.cleanup_table(table.table_id)
            with contextlib.suppress(TelegramBadRequest):
                await call.message.edit_text("🛑 Lobby closed (all players left).")
            await call.answer("Left & closed empty lobby.")
            return
        with contextlib.suppress(TelegramBadRequest):
            await call.message.edit_text(
                table_service.lobby_text(table),
                parse_mode="HTML",
                reply_markup=table_service.lobby_keyboard(table),
            )
        await call.answer("Left table.")
        return

    if action == "start":
        if uid != table.creator_id and not is_admin:
            await call.answer("Only the creator can Force Start.", show_alert=True)
            return
        if len(table.seats) < 2:
            await call.answer("Need at least 2 players to start!", show_alert=True)
            return
        await call.answer("Starting round!")
        await table_service.begin_round(bot, table)
        return

    if action == "cancel":
        if uid != table.creator_id and not is_admin:
            await call.answer("Only creator/admin can cancel.", show_alert=True)
            return
        await table_service.cancel_and_refund(table.table_id)
        await call.message.edit_text("🛑 Table cancelled.")
        await call.answer("Cancelled.")
        return

    # In-game actions
    try:
        if action == "see":
            seat = table.get_seat(uid)
            if seat is None:
                await call.answer("You are not in this round.", show_alert=True)
                return
            was_blind = seat.status == "BLIND"
            table.see_cards(uid)
            ok_dm = await table_service.send_dm_hand(bot, table, seat)
            if not ok_dm:
                if was_blind:
                    seat.status = "BLIND"
                await call.answer("Could not DM you! Open Bot DM and press /start.", show_alert=True)
                return
            await call.answer("📩 Secret cards sent to your DM!", show_alert=False)
            if was_blind:
                await table_service.publish_table_state(bot, table)
            return

        if action == "call":
            res = table.bet(uid, is_raise=False)
            await call.answer("Bet placed!")
            await table_service.handle_post_action(bot, table, res)
            return

        if action == "raise":
            res = table.bet(uid, is_raise=True)
            await call.answer("Raised!")
            await table_service.handle_post_action(bot, table, res)
            return

        if action == "pack":
            res = table.pack(uid)
            await call.answer("Packed 🏳️")
            await table_service.handle_post_action(bot, table, res)
            return

        if action == "sideshow":
            table.request_sideshow(uid)
            await call.answer("Sideshow requested!")
            await table_service.publish_table_state(bot, table)
            await table_service._maybe_run_bot_turn(bot, table)
            return

        if action in ("ss_yes", "ss_no"):
            res = table.respond_sideshow(uid, accept=(action == "ss_yes"))
            await call.answer("Sideshow resolved!")
            await table_service.send_sideshow_duel_dms(bot, table, res)
            await table_service.handle_post_action(bot, table, res)
            return

        if action == "show":
            res = table.request_show(uid)
            await call.answer("Showdown! 🃏")
            await table_service.handle_post_action(bot, table, res)
            return
    except ValueError as e:
        await call.answer(str(e), show_alert=True)
