"""Teen Patti table setup, lobby, /play_bot, /cancel, and live gameplay callbacks."""

from __future__ import annotations

import contextlib
import html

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


def _mode_select_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🃏 Classic", callback_data="cfg:mode:classic"),
                InlineKeyboardButton(text="🔄 Muflis", callback_data="cfg:mode:muflis"),
            ],
            [
                InlineKeyboardButton(text="🔥 AK47", callback_data="cfg:mode:ak47"),
                InlineKeyboardButton(text="👑 Hukam", callback_data="cfg:mode:hukam"),
            ],
            [InlineKeyboardButton(text="⬅️ Back", callback_data="quick:home")],
        ]
    )


SEED_PRESETS = (0, 500, 1000, 5000)


def _config_keyboard(cfg: TableConfig, allow_custom_boot: bool, allow_seed: bool = True) -> InlineKeyboardMarkup:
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
        row_boot2.append(InlineKeyboardButton(text="✏️ Custom", callback_data="cfg:custom:boot"))

    pl_row = [
        InlineKeyboardButton(
            text=("✅ " if cfg.pot_limit_multiplier == m else "") + ("∞ No Limit" if m == 0 else f"{m}× Limit"),
            callback_data=f"cfg:pl:{m}",
        )
        for m in (64, 128, 256, 0)
    ]
    seed_row = [
        InlineKeyboardButton(
            text=("✅ " if cfg.seed_pot == v else "") + ("🌱 No Seed" if v == 0 else f"🌱 Seed {v:,}"),
            callback_data=f"cfg:seed:{v}",
        )
        for v in SEED_PRESETS
    ]
    rows = [row_boot, row_boot2]
    if allow_seed:
        rows.append(seed_row)
    rows.append(pl_row)
    rows.append([InlineKeyboardButton(text="✏️ Custom Pot Limit", callback_data="cfg:custom:plimit")])
    return InlineKeyboardMarkup(
        inline_keyboard=[
            *rows,
            [
                InlineKeyboardButton(text="🚀 Open Lobby", callback_data="cfg:open"),
                InlineKeyboardButton(text="⬅️ Change Mode", callback_data="cfg:start"),
            ],
        ]
    )


def _config_text(cfg: TableConfig) -> str:
    pl_txt = "No Limit" if cfg.pot_limit_multiplier == 0 else f"{cfg.pot_limit:,} ({cfg.pot_limit_multiplier}×)"
    seed_txt = f"{cfg.seed_pot:,}" if cfg.seed_pot > 0 else "None"
    example = cfg.boot_amount * 4 + cfg.seed_pot
    return (
        f"⚙️ <b>Setup Table — {cfg.variation.upper()}</b>\n\n"
        f"• <b>Boot / Pot Entry:</b> <code>{cfg.boot_amount:,}</code> 🪙\n"
        f"• <b>Starting Pot:</b> boot × players + seed  (4 players = <code>{example:,}</code>)\n"
        f"• <b>Seed Pot (host adds):</b> <code>{seed_txt}</code>\n"
        f"• <b>Pot Limit:</b> <code>{pl_txt}</code> — game auto-Shows when the pot reaches it\n"
        f"• <b>Max Chaal:</b> <code>{cfg.max_chaal:,}</code> ({cfg.max_chaal_multiplier}×)\n"
        f"• <b>Max Blind Rounds:</b> <code>{cfg.max_blind_rounds or 'Unlimited'}</code>\n\n"
        "<i>Pick Boot, Seed &amp; Pot Limit, then tap 🚀 Open Lobby:</i>"
    )


async def _send_dm_activate_prompt(bot: Bot, chat_id: int, display_name: str) -> None:
    me = await bot.get_me()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📩 Open Bot & Press START", url=f"https://t.me/{me.username}?start=join")]
        ]
    )
    await bot.send_message(
        chat_id,
        f"🔒 <b>{html.escape(display_name)}</b>, activate private card delivery once!\n\n"
        "1️⃣ Tap <b>📩 Open Bot &amp; Press START</b> below\n"
        "2️⃣ Press <b>START</b> at the bottom of that chat\n"
        "3️⃣ Come back here and tap <b>🪑 Join Table</b>!",
        parse_mode="HTML",
        reply_markup=kb,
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


async def _open_lobby_message(
    bot: Bot,
    chat_id: int,
    creator_id: int,
    username: str,
    display_name: str,
    cfg: TableConfig,
    edit_message: Message | None = None,
) -> None:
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
    table_service.xmas = bool(settings.get("christmas_theme", True))
    countdown = int(settings.get("lobby_countdown_seconds", 30))
    await table_service.start_lobby_countdown(bot, table, countdown)

    if edit_message is not None:
        with contextlib.suppress(TelegramBadRequest):
            await edit_message.edit_text(
                table_service.lobby_text(table),
                parse_mode="HTML",
                reply_markup=table_service.lobby_keyboard(table),
            )
            table.message_id = edit_message.message_id
            return

    msg = await bot.send_message(
        chat_id,
        table_service.lobby_text(table),
        parse_mode="HTML",
        reply_markup=table_service.lobby_keyboard(table),
    )
    table.message_id = msg.message_id


@router.callback_query(F.data.startswith("cfg:"))
async def cb_config(call: CallbackQuery, bot: Bot) -> None:
    if not call.from_user or not call.message:
        return
    u = call.from_user
    key = (call.message.chat.id, u.id)
    parts = call.data.split(":")
    action = parts[1]
    settings = await db.get_settings()

    if action == "start":
        if not settings.get("tables_enabled", True):
            await call.answer("🚫 Teen Patti tables are currently disabled.", show_alert=True)
            return
        if table_service.get_table_by_chat(call.message.chat.id) is not None:
            await call.answer("⚠️ A table is already active here. Use /cancel first.", show_alert=True)
            return
        await economy_service.ensure_user(u.id, username=u.username or "", display_name=u.full_name)
        if not await table_service.ensure_dm_open(bot, u.id):
            await call.answer("Activate Bot DM first!", show_alert=True)
            await _send_dm_activate_prompt(bot, call.message.chat.id, u.full_name)
            return
        table_service.pending_configs[key] = await _build_default_config()
        await call.message.edit_text(
            "🃏 <b>Step 1/2 — Select Game Mode</b>\n\nChoose a Teen Patti variation:",
            parse_mode="HTML",
            reply_markup=_mode_select_keyboard(),
        )
        await call.answer()
        return

    cfg = table_service.pending_configs.get(key)
    if cfg is None:
        await call.answer("⚠️ Only the host who tapped Start Game can configure this.", show_alert=True)
        return

    if action == "abort":
        table_service.pending_configs.pop(key, None)
        await call.message.edit_text("❌ Table setup cancelled.")
        await call.answer()
        return

    if action == "open":
        table_service.pending_configs.pop(key, None)
        await _open_lobby_message(
            bot,
            call.message.chat.id,
            u.id,
            u.username or "",
            u.full_name,
            cfg,
            edit_message=call.message,
        )
        await call.answer("Lobby opened!")
        return

    if action == "mode":
        cfg.variation = parts[2]  # type: ignore[assignment]
    elif action == "boot":
        cfg.boot_amount = int(parts[2])
    elif action == "pl":
        cfg.pot_limit_multiplier = int(parts[2])
    elif action == "seed":
        if not settings.get("allow_seed_pot", True):
            await call.answer("Seed pot is disabled by the admin.", show_alert=True)
            return
        cfg.seed_pot = max(0, int(parts[2]))
    elif action == "custom":
        if parts[2] not in ("boot", "seed", "plimit"):
            await call.answer()
            return
        _CUSTOM_INPUT_WAIT[key] = parts[2]
        label = {"boot": "BOOT", "seed": "SEED POT", "plimit": "POT LIMIT"}[parts[2]]
        await call.message.answer(
            f"✏️ Reply with your custom <b>{label}</b> chip amount (number):",
            parse_mode="HTML",
        )
        await call.answer()
        return

    kb = _config_keyboard(
        cfg,
        allow_custom_boot=bool(settings.get("allow_custom_boot", True)),
        allow_seed=bool(settings.get("allow_seed_pot", True)),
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
        cfg.seed_pot = max(0, min(val, int(settings.get("max_boot", 50000)) * 10))
    elif field_name == "plimit":
        # Host enters the pot limit in chips; it is stored as a multiple of the boot.
        cfg.pot_limit_multiplier = max(2, min(1000, round(val / max(1, cfg.boot_amount))))

    kb = _config_keyboard(
        cfg,
        allow_custom_boot=bool(settings.get("allow_custom_boot", True)),
        allow_seed=bool(settings.get("allow_seed_pot", True)),
    )
    await message.answer(_config_text(cfg), parse_mode="HTML", reply_markup=kb)


def _bot_mode_keyboard(uid: int, boot: int, bots: int) -> InlineKeyboardMarkup:
    def b(label: str, var: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=label, callback_data=f"bm:s:{var}:{boot}:{bots}:{uid}")

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [b("🃏 Classic", "classic"), b("🔄 Muflis", "muflis")],
            [b("🔥 AK47", "ak47"), b("👑 Hukam", "hukam")],
        ]
    )


async def _send_bot_mode_picker(bot: Bot, chat_id: int, uid: int, boot: int, bots: int) -> None:
    await bot.send_message(
        chat_id,
        "🤖 <b>Play vs Bots</b>\n\nChoose a game mode:",
        parse_mode="HTML",
        reply_markup=_bot_mode_keyboard(uid, boot, bots),
    )


@router.callback_query(F.data.startswith("bm:"))
async def cb_bot_mode(call: CallbackQuery, bot: Bot) -> None:
    if not call.from_user or not call.message:
        return
    parts = (call.data or "").split(":")
    u = call.from_user
    chat_id = call.message.chat.id
    try:
        if parts[1] == "menu" and len(parts) >= 4:
            await call.answer()
            await _send_bot_mode_picker(bot, chat_id, u.id, int(parts[2]), int(parts[3]))
            return
        if parts[1] == "s" and len(parts) >= 6:
            var, boot, bots, owner = parts[2], int(parts[3]), int(parts[4]), int(parts[5])
            if owner != u.id:
                await call.answer("Only the player who opened this can choose.", show_alert=True)
                return
            if var not in VARIATIONS:
                await call.answer()
                return
            await call.answer(f"{var.upper()} selected!")
            with contextlib.suppress(Exception):
                await call.message.delete()
            await _start_bot_match(
                bot, chat_id, u.id, u.username or "", u.full_name, boot or None, var, bot_count=bots
            )
            return
    except (ValueError, IndexError):
        pass
    await call.answer()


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
        await _send_dm_activate_prompt(bot, chat_id, display_name)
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
    await table_service.pump(table, lambda: table_service.begin_round(bot, table))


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
    if var_arg is None:
        await _send_bot_mode_picker(bot, message.chat.id, message.from_user.id, boot_arg or 0, bot_count)
        return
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
        await _send_dm_activate_prompt(bot, message.chat.id, u.full_name)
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
    await _send_bot_mode_picker(bot, call.message.chat.id, call.from_user.id, 0, 1)


@router.callback_query(F.data == "quick:tournament")
async def cb_quick_tournament(call: CallbackQuery, bot: Bot) -> None:
    if not call.from_user or not call.message:
        return
    u = call.from_user
    settings = await db.get_settings()
    if not settings.get("tables_enabled", True):
        await call.answer("🚫 Tables are currently disabled.", show_alert=True)
        return
    if table_service.get_table_by_chat(call.message.chat.id) is not None:
        await call.answer("⚠️ A table is already active here. Use /cancel first.", show_alert=True)
        return
    await economy_service.ensure_user(u.id, username=u.username or "", display_name=u.full_name)
    if not await table_service.ensure_dm_open(bot, u.id):
        await call.answer("Activate Bot DM first!", show_alert=True)
        await _send_dm_activate_prompt(bot, call.message.chat.id, u.full_name)
        return
    cfg = await _build_default_config(boot_override=500, var_override="classic")
    cfg.seed_pot = 1000
    await call.answer("Tournament Lobby opened!")
    await _open_lobby_message(
        bot, call.message.chat.id, u.id, u.username or "", u.full_name, cfg, edit_message=call.message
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


@router.message(Command("reload"))
async def cmd_reload(message: Message, bot: Bot, is_admin: bool = False) -> None:
    if not message.from_user:
        return
    table = table_service.get_table_by_chat(message.chat.id)
    if table is None:
        await message.answer("ℹ️ No active Teen Patti table in this chat.")
        return

    allowed = is_admin or message.from_user.id == table.creator_id or table.get_seat(message.from_user.id) is not None
    if not allowed and message.chat.type in ("group", "supergroup"):
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
            allowed = member.status in ("creator", "administrator")
        except Exception:
            allowed = False
    if not allowed:
        await message.answer("🚫 Only seated players or admins can reload this table.")
        return

    await message.answer("🔄 Reloading table...")
    await table_service.reload_table(bot, table)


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

    if action == "rematch" and len(parts) >= 5:
        await call.answer("Rematch!")
        await _start_bot_match(
            bot,
            call.message.chat.id,
            uid,
            uname,
            dname,
            int(parts[2]),
            parts[3],
            bot_count=int(parts[4]),
        )
        return

    table = table_service.get_table(tid)
    if table is None:
        await call.answer("⚠️ This table has already finished.", show_alert=True)
        return

    if action == "emo":
        err = await table_service.send_emote(bot, table, uid, parts[3] if len(parts) >= 4 else "", dname)
        await call.answer(err or "Sent!", show_alert=bool(err and "seated" in err))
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
            await call.answer("Tap 'Open Bot & Press START' first!", show_alert=True)
            await _send_dm_activate_prompt(bot, call.message.chat.id, dname)
            return
        chips = await economy_service.get_chips(uid)
        try:
            table.join_seat(uid, uname, dname, chips)
        except ValueError as e:
            await call.answer(str(e), show_alert=True)
            return

        if len(table.seats) >= 2 and not table_service.has_active_lobby_timer(table.table_id):
            settings = await db.get_settings()
            await table_service.start_lobby_countdown(bot, table, int(settings.get("lobby_countdown_seconds", 30)))

        with contextlib.suppress(Exception):
            await call.answer("Joined table!")
        await table_service.sync_active_db(table)
        with contextlib.suppress(TelegramBadRequest):
            await call.message.edit_text(
                table_service.lobby_text(table),
                parse_mode="HTML",
                reply_markup=table_service.lobby_keyboard(table),
            )
        rem_s = table_service.remaining_lobby_seconds(table.table_id)
        timer_txt = f" • Match starts in <b>{rem_s}s</b>!" if (len(table.seats) >= 2 and rem_s > 0) else ""
        await bot.send_message(
            call.message.chat.id,
            f"🪑 <a href='tg://user?id={uid}'>{html.escape(dname)}</a> joined the table! "
            f"(<b>{len(table.seats)}/8</b>){timer_txt}",
            parse_mode="HTML",
        )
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
        table_service.spawn(table, lambda: table_service.begin_round(bot, table))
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
            await call.answer("📩 Secret cards sent to your DM!", show_alert=False)

            async def _dm(seat=seat, was_blind=was_blind) -> None:
                ok_dm = await table_service.send_dm_hand(bot, table, seat)
                if not ok_dm:
                    if was_blind:
                        seat.status = "BLIND"
                    with contextlib.suppress(Exception):
                        await bot.send_message(
                            table.chat_id,
                            f"⚠️ <b>{html.escape(dname)}</b>, I couldn't DM you! Open the bot DM, press /start, then tap 👁️ See Cards again.",
                            parse_mode="HTML",
                        )
                    return
                if was_blind:
                    await table_service.publish_table_state(bot, table)

            table_service.spawn(table, _dm)
            return

        if action == "call":
            res = table.bet(uid, is_raise=False)
            await call.answer("Bet placed!")
            table_service.spawn(table, lambda res=res: table_service.handle_post_action(bot, table, res))
            return

        if action == "raise":
            res = table.bet(uid, is_raise=True)
            await call.answer("Raised!")
            table_service.spawn(table, lambda res=res: table_service.handle_post_action(bot, table, res))
            return

        if action == "pack":
            res = table.pack(uid)
            await call.answer("Packed 🏳️")
            table_service.spawn(table, lambda res=res: table_service.handle_post_action(bot, table, res))
            return

        if action == "sideshow":
            table.request_sideshow(uid)
            await call.answer("Sideshow requested!")

            async def _ss_req() -> None:
                await table_service.publish_table_state(bot, table)
                await table_service._maybe_run_bot_turn(bot, table)

            table_service.spawn(table, _ss_req)
            return

        if action in ("ss_yes", "ss_no"):
            res = table.respond_sideshow(uid, accept=(action == "ss_yes"))
            await call.answer("Sideshow resolved!")
            async def _ss(res=res) -> None:
                await table_service.send_sideshow_duel_dms(bot, table, res)
                await table_service.handle_post_action(bot, table, res)

            table_service.spawn(table, _ss)
            return

        if action == "show":
            res = table.request_show(uid)
            await call.answer("Showdown! 🃏")
            table_service.spawn(table, lambda res=res: table_service.handle_post_action(bot, table, res))
            return
    except ValueError as e:
        await call.answer(str(e), show_alert=True)
