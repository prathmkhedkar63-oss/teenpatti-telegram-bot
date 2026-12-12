"""/guide — full, button-driven, beginner-friendly gameplay guide for every mode."""

from __future__ import annotations

import contextlib

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

router = Router(name="guide")

GUIDE_HOME = (
    "📚 <b>Teen Patti Guide</b>\n\n"
    "New? Start with <b>🚀 Quick Start</b>.\n"
    "Tap a topic 👇"
)

# key -> (button label, page text). Order here = Prev/Next order.
GUIDE_PAGES: dict[str, tuple[str, str]] = {
    "quick": (
        "🚀 Quick Start",
        "🚀 <b>Quick Start</b>\n\n"
        "<b>Goal:</b> win the pot with the best 3 cards — or make everyone else pack.\n\n"
        "1️⃣ Press <b>START</b> in the bot's private chat once (cards come by DM)\n"
        "2️⃣ In the group: /start → 🃏 <b>Start Game</b> → pick mode &amp; boot → 🚀 <b>Open Lobby</b>\n"
        "3️⃣ Friends tap 🪑 <b>Join Table</b>\n"
        "4️⃣ Everyone pays the <b>Boot</b> and gets 3 hidden cards\n"
        "5️⃣ On your turn: 👁️ <b>See Cards</b>, then bet, raise or 🏳️ <b>Pack</b>\n"
        "6️⃣ Last player left (or best hand at Show) wins 🏆\n\n"
        "⏰ 45 sec per turn, or you auto-pack.\n"
        "🤖 Alone? Use /play_bot.",
    ),
    "ranks": (
        "🏆 Hand Ranks",
        "🏆 <b>Hand Ranks (Best → Worst)</b>\n\n"
        "1. <b>Trail</b> — 3 same rank (<code>A-A-A</code> best)\n"
        "2. <b>Pure Sequence</b> — 3 in a row, same suit\n"
        "3. <b>Sequence</b> — 3 in a row\n"
        "4. <b>Color</b> — same suit\n"
        "5. <b>Pair</b> — 2 same rank\n"
        "6. <b>High Card</b> — nothing else\n\n"
        "Best sequence: <code>A-2-3</code>, then <code>A-K-Q</code> … <code>4-3-2</code>.\n"
        "<code>K-A-2</code> is not valid.",
    ),
    "betting": (
        "💰 Betting",
        "💰 <b>Betting</b>\n\n"
        "🕶️ <b>Blind</b> (not seen): bet <b>1×</b> stake · Raise <b>2×</b>\n"
        "👁️ <b>Seen</b>: Chaal <b>2×</b> stake · Raise <b>4×</b>\n"
        "🏳️ <b>Pack</b>: fold, lose what you put in\n"
        "🔥 <b>All-In</b>: not enough chips? Put in all you have\n\n"
        "🤝 <b>Sideshow:</b> 3+ players, you &amp; previous player both Seen. Pay a Chaal; "
        "bot compares secretly, weaker packs (tie = you pack).\n"
        "🃏 <b>Show:</b> only when 2 players left. Pay a Chaal, best hand wins.\n\n"
        "<b>Limits:</b> Max Chaal 32× boot · max 4 blind bets · "
        "pot limit (128× boot) = auto-Show.",
    ),
    "classic": (
        "🃏 Classic",
        "🃏 <b>Classic</b>\n\n"
        "Normal Teen Patti. No wildcards.\n"
        "Trail &gt; Pure Seq &gt; Sequence &gt; Color &gt; Pair &gt; High Card.\n\n"
        "💡 Best for beginners. Pair of Aces or better is strong.",
    ),
    "muflis": (
        "🔄 Muflis",
        "🔄 <b>Muflis</b> — lowest hand wins!\n\n"
        "Rankings are <b>reversed</b>. No wildcards.\n"
        "Best hand: <code>5-3-2</code> (mixed suits).\n"
        "Worst hand: <code>A-A-A</code>.\n\n"
        "💡 Trail, Sequence and Color are now bad news.",
    ),
    "ak47": (
        "🔥 AK47",
        "🔥 <b>AK47</b>\n\n"
        "Every <b>A, K, 4, 7</b> is a <b>wildcard</b> — it becomes any card you need.\n\n"
        "• <code>A-K-9</code> → Trail of 9s\n"
        "• <code>4-7-K</code> → Trail of Aces\n"
        "Ranks same as Classic.\n\n"
        "💡 Strong hands are common — be careful with a plain Pair.",
    ),
    "hukam": (
        "👑 Hukam",
        "👑 <b>Hukam</b>\n\n"
        "One <b>Joker card</b> is shown on the table. Every card of that <b>rank</b> is wild for all.\n\n"
        "• Joker = <code>9♦</code> → every 9 is wild\n"
        "• <code>9-9-J</code> → Trail of Jacks\n"
        "Ranks same as Classic. New Joker each round.\n\n"
        "💡 Check the Joker before you bet.",
    ),
    "fun": (
        "🎅 Fun & Rewards",
        "🎅 <b>Fun &amp; Rewards</b>\n\n"
        "🎡 <b>/spin</b> — free Lucky Spin every 24h (jackpot 10,000!)\n"
        "🎁 <b>Santa Gifts</b> — after a round, Santa may drop free chips for a random player (max 3/day)\n"
        "🏅 <b>/badges</b> — 16 achievements (First Win, Blind Legend, Comeback King…)\n"
        "⚔️ <b>/vs @user</b> — head-to-head record card with a friend\n"
        "😎 <b>Emotes</b> — tap 😎 😡 🤣 🔥 🎅 under the table to react\n"
        "💡 <b>Hand hint</b> — See Cards also tells you how strong your hand is",
    ),
    "more": (
        "📦 Bot · Chips · FAQ",
        "📦 <b>More</b>\n\n"
        "🤖 <b>/play_bot</b> — 1–4 AI players. Example: <code>/play_bot 3 500 hukam</code>\n"
        "🏟️ <b>/tournament 500</b> — buy-in lobby with bonus pot\n"
        "🎁 <b>/daily</b> — bonus every 24h (streak up to 7 days). 0 chips = free rescue\n"
        "💸 <b>/gift @user 500</b> — send chips\n"
        "📊 /wallet · /card · /history · /leaderboard\n"
        "⚙️ <b>Setup:</b> host can pick Boot, 🌱 Seed pot &amp; Pot Limit before opening the lobby\n\n"
        "<b>Cards not arriving?</b> Press START in the bot's DM, then tap 👁️ again.\n"
        "<b>Table stuck?</b> /reload — or host uses /cancel (refund).",
    ),
}

# Grid layout for the main menu.
_MENU_ROWS: list[list[str]] = [
    ["quick", "ranks"],
    ["betting", "more"],
    ["classic", "muflis"],
    ["ak47", "hukam"],
    ["fun"],
]
_ORDER: list[str] = list(GUIDE_PAGES.keys())


def guide_menu_kb() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=GUIDE_PAGES[k][0], callback_data=f"guide:{k}") for k in row]
        for row in _MENU_ROWS
    ]
    rows.append([InlineKeyboardButton(text="🃏 Start Playing", callback_data="quick:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def guide_page_kb(key: str) -> InlineKeyboardMarkup:
    idx = _ORDER.index(key)
    nav: list[InlineKeyboardButton] = []
    if idx > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Prev", callback_data=f"guide:{_ORDER[idx - 1]}"))
    nav.append(InlineKeyboardButton(text="📚 Menu", callback_data="guide:menu"))
    if idx < len(_ORDER) - 1:
        nav.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"guide:{_ORDER[idx + 1]}"))
    return InlineKeyboardMarkup(inline_keyboard=[nav])


@router.message(Command("guide"))
async def cmd_guide(message: Message) -> None:
    await message.answer(GUIDE_HOME, parse_mode="HTML", reply_markup=guide_menu_kb())


@router.callback_query(F.data.startswith("guide:"))
async def cb_guide(call: CallbackQuery) -> None:
    if not call.message:
        await call.answer()
        return
    key = (call.data or "").split(":", 1)[1]
    if key == "menu":
        text, kb = GUIDE_HOME, guide_menu_kb()
    elif key in GUIDE_PAGES:
        text, kb = GUIDE_PAGES[key][1], guide_page_kb(key)
    else:
        await call.answer()
        return
    with contextlib.suppress(TelegramBadRequest):
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await call.answer()
