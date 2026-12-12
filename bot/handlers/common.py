"""Player economy, profile, career card, leaderboard, and 5-page interactive rules."""

from __future__ import annotations

import asyncio

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.services.economy_service import economy_service
from bot.services.media_service import media_service
from database.json_manager import db
from game_engine.card_renderer import render_async, render_leaderboard_card, render_player_card

router = Router(name="common")

RULES_PAGES = [
    (
        "📖 <b>Teen Patti Rules (1/5) — Basics & Boot</b>\n\n"
        "• Played with a standard 52-card deck (2–8 players).\n"
        "• Every player puts the <b>Boot</b> (initial ante) into the pot.\n"
        "• Each player is dealt <b>3 face-down cards</b>.\n"
        "• You start <b>BLIND</b> — tap <b>👁️ See Cards</b> to receive your secret hand in Bot DM!"
    ),
    (
        "📖 <b>Teen Patti Rules (2/5) — Hand Rankings (High → Low)</b>\n\n"
        "1. <b>Trail (Trio):</b> Three of a kind (<code>A-A-A</code> highest).\n"
        "2. <b>Pure Sequence:</b> Straight flush (<code>A-2-3</code> highest, then <code>A-K-Q</code>…<code>4-3-2</code>; <code>2-A-K</code> is invalid).\n"
        "3. <b>Sequence:</b> Straight (<code>A-2-3</code> highest).\n"
        "4. <b>Color (Flush):</b> Same suit.\n"
        "5. <b>Pair:</b> Two cards of same rank.\n"
        "6. <b>High Card:</b> Highest card wins."
    ),
    (
        "📖 <b>Teen Patti Rules (3/5) — Blind vs. Seen Betting</b>\n\n"
        "• <b>Blind Player:</b> Bets <b>1×</b> current stake (or <b>2×</b> to Raise).\n"
        "• <b>Seen Player:</b> Must bet at least <b>2×</b> current stake (<b>Chaal</b>), or <b>4×</b> to Raise.\n"
        "• <b>All-In:</b> If you have fewer chips than required, you can go All-In with side-pot protection!"
    ),
    (
        "📖 <b>Teen Patti Rules (4/5) — Sideshow & Show</b>\n\n"
        "• <b>Sideshow:</b> Available when &gt;2 players remain and both you &amp; previous player are <b>Seen</b>. Pay Chaal to compare privately; loser packs (requester packs on tie).\n"
        "• <b>Show:</b> Available when only <b>2 players</b> remain. If <b>Pot Limit</b> is reached, <b>Auto-Show</b> triggers!"
    ),
    (
        "📖 <b>Teen Patti Rules (5/5) — Variations</b>\n\n"
        "• <b>Classic:</b> Standard Teen Patti.\n"
        "• <b>Muflis:</b> Lowball — worst Classic hand wins (<code>5-3-2</code> beats <code>A-A-A</code>)!\n"
        "• <b>AK47:</b> All <code>A, K, 4, 7</code> cards are Wildcards.\n"
        "• <b>Hukam:</b> 1 public Joker card is placed on the table; every matching rank is Wild!"
    ),
]


def _rules_kb(page: int) -> InlineKeyboardMarkup:
    buttons = []
    if page > 0:
        buttons.append(InlineKeyboardButton(text="⬅️ Prev", callback_data=f"rules:{page - 1}"))
    buttons.append(InlineKeyboardButton(text=f"{page + 1}/{len(RULES_PAGES)}", callback_data="rules:noop"))
    if page < len(RULES_PAGES) - 1:
        buttons.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"rules:{page + 1}"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def build_start_hub(user_name: str, chips: int, bot_username: str, is_dm: bool) -> tuple[str, InlineKeyboardMarkup]:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="🃏 Start Game", callback_data="cfg:start"),
            InlineKeyboardButton(text="🤖 Play vs Bot", callback_data="quick:play_bot"),
        ],
        [
            InlineKeyboardButton(text="🏆 Tournament", callback_data="quick:tournament"),
            InlineKeyboardButton(text="🎁 Daily Bonus", callback_data="quick:daily"),
        ],
        [
            InlineKeyboardButton(text="📖 Rules", callback_data="rules:0"),
            InlineKeyboardButton(text="💰 Wallet", callback_data="quick:wallet"),
        ],
        [InlineKeyboardButton(text="📚 Full Guide", callback_data="guide:menu")],
    ]
    if is_dm and bot_username:
        rows.append(
            [InlineKeyboardButton(text="➕ Add Bot to Group", url=f"https://t.me/{bot_username}?startgroup=true")]
        )
    text = (
        f"🃏 <b>Teen Patti Casino Hub</b>\n\n"
        f"👋 Welcome, <b>{user_name}</b>!\n"
        f"🪙 Chip Balance: <b>{chips:,}</b>\n\n"
        "Tap <b>🃏 Start Game</b> below to pick a mode, set the Boot/Pot, and open a table right here!"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot) -> None:
    user = message.from_user
    if not user:
        return
    is_dm = message.chat.type == "private"
    info = await economy_service.ensure_user(
        user.id,
        username=user.username or "",
        display_name=user.full_name,
        dm_opened=True if is_dm else None,
    )
    me = await bot.get_me()
    text, kb = build_start_hub(user.full_name, info["chips"], me.username or "", is_dm)
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "quick:home")
async def cb_start_home(call: CallbackQuery, bot: Bot) -> None:
    if not call.from_user or not call.message:
        return
    is_dm = call.message.chat.type == "private"
    chips = await economy_service.get_chips(call.from_user.id)
    me = await bot.get_me()
    text, kb = build_start_hub(call.from_user.full_name, chips, me.username or "", is_dm)
    await call.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await call.answer()


@router.callback_query(F.data == "quick:wallet")
async def cb_quick_wallet(call: CallbackQuery) -> None:
    if not call.from_user:
        return
    chips = await economy_service.get_chips(call.from_user.id)
    await call.answer(f"🪙 Your Balance: {chips:,} chips", show_alert=True)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "🃏 <b>Teen Patti Bot Commands</b>\n\n"
        "• /start — Open Teen Patti Hub (Start Game, Modes, Boot &amp; Lobby)\n"
        "• /play_bot [1-4] [boot] [variation] — Play vs Smart Bot AI\n"
        "• /tournament [buy_in] — Host a Sit-n-Go Tournament\n"
        "• /cancel — Cancel active table &amp; refund pot\n"
        "• /daily — Claim 24h bonus (with streak) or rescue top-up\n"
        "• /wallet, /gift @user &lt;amount&gt;\n"
        "• /card, /profile, /stats, /history, /leaderboard, /rules\n"
        "• /guide — Full gameplay guide for all modes (with buttons)",
        parse_mode="HTML",
    )


@router.message(Command("rules"))
async def cmd_rules(message: Message) -> None:
    await message.answer(RULES_PAGES[0], parse_mode="HTML", reply_markup=_rules_kb(0))


@router.callback_query(F.data.startswith("rules:"))
async def cb_rules(call: CallbackQuery) -> None:
    arg = call.data.split(":", 1)[1]
    if arg == "noop":
        await call.answer()
        return
    page = max(0, min(len(RULES_PAGES) - 1, int(arg)))
    if call.message:
        await call.message.edit_text(RULES_PAGES[page], parse_mode="HTML", reply_markup=_rules_kb(page))
    await call.answer()


@router.message(Command("daily"))
async def cmd_daily(message: Message) -> None:
    if not message.from_user:
        return
    ok, amt, bal, msg = await economy_service.claim_daily(message.from_user.id)
    await message.answer(f"{msg}\n🪙 Balance: <b>{bal:,}</b>", parse_mode="HTML")


@router.callback_query(F.data == "quick:daily")
async def cb_quick_daily(call: CallbackQuery) -> None:
    if not call.from_user:
        return
    _, _, bal, msg = await economy_service.claim_daily(call.from_user.id)
    await call.answer(f"{msg} (Balance: {bal:,})", show_alert=True)


@router.message(Command("wallet"))
async def cmd_wallet(message: Message) -> None:
    if not message.from_user:
        return
    info = await economy_service.ensure_user(
        message.from_user.id,
        username=message.from_user.username or "",
        display_name=message.from_user.full_name,
    )
    await message.answer(f"🪙 <b>{message.from_user.full_name}'s Wallet:</b> <code>{info['chips']:,}</code> chips", parse_mode="HTML")


@router.message(Command("gift"))
async def cmd_gift(message: Message) -> None:
    if not message.from_user or not message.text:
        return
    parts = message.text.split()
    target_id: int | None = None
    amount: int | None = None

    if message.reply_to_message and message.reply_to_message.from_user and len(parts) >= 2:
        target_id = message.reply_to_message.from_user.id
        if parts[1].isdigit():
            amount = int(parts[1])
    elif len(parts) >= 3:
        found = await economy_service.find_user_by_query(parts[1])
        if found:
            target_id = int(found["user_id"])
        if parts[2].isdigit():
            amount = int(parts[2])

    if target_id is None or amount is None:
        await message.answer("Usage: <code>/gift @username 500</code> or reply to a user with <code>/gift 500</code>", parse_mode="HTML")
        return

    ok, msg = await economy_service.transfer_chips(message.from_user.id, target_id, amount)
    await message.answer(("✅ " if ok else "❌ ") + msg)


@router.message(Command("profile", "stats", "card"))
async def cmd_profile_card(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    u = message.from_user
    info = await economy_service.ensure_user(u.id, username=u.username or "", display_name=u.full_name)
    settings = await db.get_settings()
    quality = int(settings.get("card_render_quality", 88))
    avatar = await media_service.get_avatar_bytes(bot, u.id)
    img_bytes = await render_async(
        render_player_card,
        u.full_name,
        u.username or "",
        info["chips"],
        info["stats"],
        avatar,
        quality,
    )
    st = info["stats"]
    caption = (
        f"🃏 <b>{u.full_name}</b>\n"
        f"🪙 Chips: <b>{info['chips']:,}</b>  •  🎮 Games: <b>{st['games_played']}</b>  •  🏆 Wins: <b>{st['games_won']}</b>"
    )
    await media_service.send_scene(bot, message.chat.id, img_bytes, caption, filename="career.jpg")


@router.message(Command("history"))
async def cmd_history(message: Message) -> None:
    if not message.from_user:
        return
    info = await economy_service.ensure_user(message.from_user.id)
    hist = info["stats"].get("history", [])
    if not hist:
        await message.answer("📜 No recent rounds recorded yet.")
        return
    lines = ["📜 <b>Last 10 Rounds</b>"]
    for h in reversed(hist[-10:]):
        icon = "🏆" if h.get("won") else "🏳️"
        net = int(h.get("net", 0))
        sign = "+" if net >= 0 else ""
        lines.append(f"{icon} [{h.get('mode', 'classic').upper()}] Pot {h.get('pot', 0):,} • Net <b>{sign}{net:,}</b>")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("leaderboard"))
async def cmd_leaderboard(message: Message, bot: Bot) -> None:
    top = await economy_service.get_leaderboard(limit=10)
    if not top:
        await message.answer("🏆 Leaderboard is empty.")
        return
    settings = await db.get_settings()
    quality = int(settings.get("card_render_quality", 88))
    top_ids = [int(r.get("user_id", 0)) for r in top[:3] if int(r.get("user_id", 0)) > 0]
    av_results = await asyncio.gather(*(media_service.get_avatar_bytes(bot, uid) for uid in top_ids), return_exceptions=True)
    avatars = {uid: (res if isinstance(res, bytes) else None) for uid, res in zip(top_ids, av_results)}
    img_bytes = await render_async(render_leaderboard_card, top, quality, avatars)
    lines = ["🏆 <b>Top Players</b>"]
    for i, r in enumerate(top[:10], start=1):
        lines.append(f"{i}. <b>{r['display_name']}</b> — {r['chips']:,} 🪙 ({r['games_won']} wins)")
    await media_service.send_scene(bot, message.chat.id, img_bytes, "\n".join(lines), filename="leaderboard.jpg")
