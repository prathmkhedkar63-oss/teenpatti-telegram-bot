"""/guide — full, button-driven, beginner-friendly gameplay guide for every mode."""

from __future__ import annotations

import contextlib

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

router = Router(name="guide")

GUIDE_HOME = (
    "📚 <b>Teen Patti — Complete Guide</b>\n\n"
    "New here? Tap <b>🚀 Quick Start</b> first.\n"
    "Want to master a mode? Pick it below.\n\n"
    "<i>Everything is explained in simple words. Tap any button 👇</i>"
)

# key -> (button label, page text). Order here = Prev/Next order.
GUIDE_PAGES: dict[str, tuple[str, str]] = {
    "quick": (
        "🚀 Quick Start",
        "🚀 <b>Quick Start — Play in 1 minute</b>\n\n"
        "<b>Goal:</b> Win the pot (all the chips in the middle) with the best 3 cards, "
        "or by making everyone else give up.\n\n"
        "<b>Steps:</b>\n"
        "1️⃣ Open the bot in private chat and press <b>START</b> once (so it can DM your cards).\n"
        "2️⃣ In your group send /start → tap <b>🃏 Start Game</b>.\n"
        "3️⃣ Pick a <b>mode</b> and a <b>Boot</b> amount → tap <b>🚀 Open Lobby</b>.\n"
        "4️⃣ Friends tap <b>🪑 Join Table</b>. Game starts after the countdown (or host taps <b>▶️ Force Start</b>).\n"
        "5️⃣ Everyone puts the Boot in the pot and gets 3 face-down cards.\n"
        "6️⃣ On your turn: <b>See Cards</b>, then bet, raise or pack.\n"
        "7️⃣ Last player left, or best hand at Show, wins the pot 🏆\n\n"
        "💡 <b>Alone?</b> Use /play_bot and play against smart bots!",
    ),
    "flow": (
        "🔄 Round Flow",
        "🔄 <b>How One Round Works</b>\n\n"
        "1. <b>Boot:</b> Everyone pays the same small starting amount into the pot.\n"
        "2. <b>Deal:</b> Each player gets 3 cards, face down. You are <b>BLIND</b> (haven't looked).\n"
        "3. <b>Turns:</b> Players act one by one. You have <b>45 seconds</b> per turn — "
        "if time runs out you are <b>auto-packed</b> ⏰\n"
        "4. <b>Each turn you can:</b> bet (Blind/Chaal), Raise, Pack, and sometimes Sideshow or Show.\n"
        "5. <b>End of round</b> happens when:\n"
        "   • everyone else packed → you win without showing,\n"
        "   • 2 players left and one taps <b>Show</b> → best hand wins,\n"
        "   • the <b>Pot Limit</b> is reached → automatic Show.\n\n"
        "The winner takes the whole pot. After a round you can tap a rematch / rebet button to go again.",
    ),
    "buttons": (
        "🕹️ Table Buttons",
        "🕹️ <b>What Each Button Does</b>\n\n"
        "<b>In the lobby</b>\n"
        "• 🪑 <b>Join Table</b> — take a seat (2–8 players)\n"
        "• 🚪 <b>Leave</b> — leave before the game starts\n"
        "• ▶️ <b>Force Start</b> — host starts right now (needs 2+ players)\n"
        "• ❌ <b>Cancel</b> — host/admin closes the table\n\n"
        "<b>During the game (on your turn)</b>\n"
        "• 👁️ <b>See Cards</b> — your cards arrive in the bot's private DM. Others can't see them.\n"
        "• 🕶️ <b>Blind (amount)</b> — bet without looking (cheaper)\n"
        "• 💰 <b>Chaal (amount)</b> — bet after seeing cards (costs 2× more)\n"
        "• ⬆️ <b>Raise (amount)</b> — push the stake up for everyone\n"
        "• 🔥 <b>All-In</b> — shown when you have fewer chips than needed; you put in all you have\n"
        "• 🏳️ <b>Pack</b> — fold. You lose what you already put in\n"
        "• 🤝 <b>Sideshow</b> — private card comparison with previous player\n"
        "• 🃏 <b>Show</b> — final card reveal when only 2 players remain\n"
        "• ✅ <b>Accept</b> / ❌ <b>Decline</b> — answer a Sideshow request\n\n"
        "ℹ️ Only the player whose turn it is can use action buttons.",
    ),
    "ranks": (
        "🏆 Hand Ranks",
        "🏆 <b>Hand Rankings (Best → Worst)</b>\n\n"
        "1️⃣ <b>Trail / Trio</b> — 3 cards of same rank\n"
        "   <code>A-A-A</code> is the best, <code>2-2-2</code> the lowest trail\n\n"
        "2️⃣ <b>Pure Sequence</b> — 3 in a row, <u>same suit</u>\n"
        "   <code>A-2-3</code> is highest, then <code>A-K-Q</code>, <code>K-Q-J</code> … down to <code>4-3-2</code>\n\n"
        "3️⃣ <b>Sequence</b> — 3 in a row, mixed suits\n"
        "   same order as above\n\n"
        "4️⃣ <b>Color</b> — 3 cards of same suit (not in a row)\n"
        "   compare highest card first\n\n"
        "5️⃣ <b>Pair</b> — 2 cards of same rank\n"
        "   higher pair wins; then the 3rd card\n\n"
        "6️⃣ <b>High Card</b> — nothing above\n"
        "   highest card wins\n\n"
        "⚠️ <code>Q-K-A</code> counts as a sequence, but <code>K-A-2</code> does <b>not</b> (no wrap-around).\n"
        "🃏 Card order: A (high) K Q J 10 9 8 7 6 5 4 3 2",
    ),
    "betting": (
        "💰 Betting",
        "💰 <b>Betting Made Simple</b>\n\n"
        "The table has a <b>Stake</b> (starts at the Boot amount).\n\n"
        "<b>🕶️ Blind player</b> (haven't seen cards)\n"
        "• Blind = pay <b>1× stake</b>\n"
        "• Raise = pay <b>2× stake</b>\n\n"
        "<b>👁️ Seen player</b> (looked at cards)\n"
        "• Chaal = pay <b>2× stake</b>\n"
        "• Raise = pay <b>4× stake</b>\n\n"
        "<b>Example:</b> Boot = 100\n"
        "• Blind bet → 100\n"
        "• Seen Chaal → 200\n"
        "• Blind Raise → 200 (stake becomes 200)\n\n"
        "<b>Limits</b>\n"
        "• <b>Max Chaal:</b> 32× Boot — a single bet can't go above this\n"
        "• <b>Max Blind Rounds:</b> 4 — after 4 blind bets you must See Cards\n"
        "• <b>Pot Limit:</b> when the pot hits the limit (default 128× Boot), the game <b>auto-shows</b>\n"
        "• <b>No chips?</b> You go <b>All-In</b> and stay in for what you've paid.\n\n"
        "💡 Staying blind is cheaper and can scare opponents. Seeing cards helps you decide smartly.",
    ),
    "side": (
        "🤝 Sideshow & Show",
        "🤝 <b>Sideshow &amp; Show</b>\n\n"
        "<b>🤝 Sideshow</b> — a private comparison\n"
        "• You can ask only if <b>more than 2</b> players are left\n"
        "• <b>You</b> and the <b>previous player</b> must both be <b>Seen</b>\n"
        "• You pay a Chaal to ask\n"
        "• If they <b>Accept</b>: bot compares both hands in secret. The <b>weaker hand packs</b>. "
        "If it's a tie, the requester packs.\n"
        "• If they <b>Decline</b>: game just continues\n"
        "• Both players get the duel result in DM\n\n"
        "<b>🃏 Show</b> — final reveal\n"
        "• Available only when exactly <b>2 players</b> remain\n"
        "• You pay a Chaal and both hands are revealed — the best hand wins the pot\n"
        "• Blind players usually must <b>See Cards</b> before Show\n"
        "• Pot Limit reached = <b>Auto-Show</b>\n\n"
        "💡 Sideshow is a smart way to kick out a weaker rival without a full showdown.",
    ),
    "classic": (
        "🃏 Classic Mode",
        "🃏 <b>Classic Mode — The Original</b>\n\n"
        "<b>Rule:</b> Standard Teen Patti. Best hand wins.\n"
        "<b>Wildcards:</b> None.\n"
        "<b>Ranking:</b> Trail &gt; Pure Sequence &gt; Sequence &gt; Color &gt; Pair &gt; High Card\n\n"
        "<b>Best for:</b> Beginners and traditional play.\n\n"
        "<b>Tips</b>\n"
        "• Pair of Aces or better is a strong hand\n"
        "• Any Sequence or Color is rare — bet confidently\n"
        "• High card only (like <code>9-5-2</code>)? Be careful with big raises\n\n"
        "🎮 Start it: /start → Start Game → <b>🃏 Classic</b>",
    ),
    "muflis": (
        "🔄 Muflis Mode",
        "🔄 <b>Muflis Mode — Lowest Hand Wins!</b>\n\n"
        "<b>Rule:</b> Everything is <b>reversed</b>. The <u>worst</u> Classic hand wins.\n"
        "<b>Wildcards:</b> None.\n\n"
        "<b>Best → Worst in Muflis</b>\n"
        "1. High Card (lowest wins) — <code>5-3-2</code> is the best hand!\n"
        "2. Pair (lowest pair)\n"
        "3. Color\n"
        "4. Sequence\n"
        "5. Pure Sequence\n"
        "6. Trail — <code>A-A-A</code> is the worst hand\n\n"
        "<b>Tips</b>\n"
        "• Get low, mixed-suit, non-matching cards\n"
        "• Trail, Sequence and Color are now <b>bad</b> news\n"
        "• Bluffing works great — nobody wants a \"strong\" hand\n\n"
        "🎮 Start it: /start → Start Game → <b>🔄 Muflis</b>",
    ),
    "ak47": (
        "🔥 AK47 Mode",
        "🔥 <b>AK47 Mode — Wild Cards Everywhere</b>\n\n"
        "<b>Rule:</b> Every <b>A, K, 4 and 7</b> is a <b>Wildcard</b> (that's \"AK-47\").\n"
        "A wildcard can act as <u>any card</u> to make your hand the best possible.\n\n"
        "<b>Examples</b>\n"
        "• <code>A-K-9</code> → two wilds + a 9 = Trail of 9s! 🎉\n"
        "• <code>7-Q-Q</code> → wild turns into another Q = Trail of Queens\n"
        "• <code>4-7-K</code> → three wilds = Trail of Aces (best)\n\n"
        "<b>Ranking:</b> Same as Classic. Wilds just make strong hands common.\n\n"
        "<b>Tips</b>\n"
        "• Strong hands appear a lot — don't over-trust a Pair\n"
        "• 2 wilds = instant Trail\n"
        "• Think carefully before Sideshow/Show\n\n"
        "🎮 Start it: /start → Start Game → <b>🔥 AK47</b>",
    ),
    "hukam": (
        "👑 Hukam Mode",
        "👑 <b>Hukam Mode — The Joker Card</b>\n\n"
        "<b>Rule:</b> One public <b>Hukam (Joker) card</b> is placed face-up on the table.\n"
        "Every card with the <b>same rank</b> as the Hukam card is a <b>Wildcard</b> for everyone.\n\n"
        "<b>Example</b>\n"
        "• Hukam card = <code>9♦</code> → every 9 (any suit) is wild this round\n"
        "• Your hand <code>9-9-J</code> → wilds become best → Trail of Js! 🎉\n\n"
        "<b>Ranking:</b> Same as Classic.\n\n"
        "<b>Tips</b>\n"
        "• Check the Hukam card <b>before</b> you decide to bet\n"
        "• Holding the Hukam rank = a very strong hand\n"
        "• The Hukam changes every round\n\n"
        "🎮 Start it: /start → Start Game → <b>👑 Hukam</b>",
    ),
    "bot": (
        "🤖 Play vs Bot",
        "🤖 <b>Play vs Bot — Practice Anytime</b>\n\n"
        "Nobody online? Play against smart AI players <b>Aria, Vikram, Zara &amp; Kabir</b>.\n\n"
        "<b>How to start</b>\n"
        "• Tap <b>🤖 Play vs Bot</b> in /start, or send /play_bot\n"
        "• Choose a mode (Classic / Muflis / AK47 / Hukam)\n\n"
        "<b>Quick commands</b>\n"
        "• <code>/play_bot</code> — pick mode with buttons (1 bot)\n"
        "• <code>/play_bot 3</code> — 3 bots\n"
        "• <code>/play_bot 3 500 hukam</code> — 3 bots, boot 500, Hukam mode\n"
        "• <code>/play_bot classic</code> — Classic with 1 bot\n\n"
        "<b>Good to know</b>\n"
        "• 1 to 4 bots allowed\n"
        "• Bots play by the exact same rules\n"
        "• You still play with <b>your own chips</b>\n"
        "• After a game use <b>Rematch</b> / <b>Change Mode</b> buttons",
    ),
    "tour": (
        "🏟️ Tournament",
        "🏟️ <b>Sit-n-Go Tournament</b>\n\n"
        "A quick tournament lobby with a <b>bonus prize pool</b>.\n\n"
        "<b>How it works</b>\n"
        "• Host sends <code>/tournament 500</code> (500 = buy-in/Boot) or taps <b>🏆 Tournament</b> in /start\n"
        "• Default buy-in is 500\n"
        "• The host adds a <b>bonus seed</b> to the pot (2× buy-in)\n"
        "• Players join the lobby; the match runs in Classic mode\n"
        "• Winner takes the pot including the bonus\n\n"
        "💡 Bigger buy-in = bigger pot = bigger risk. Check your /wallet first!",
    ),
    "coins": (
        "🪙 Chips & Rewards",
        "🪙 <b>Chips, Daily Bonus &amp; Gifts</b>\n\n"
        "<b>🪙 Chips</b> are game money — no real-money value.\n"
        "• New players get starter chips automatically\n"
        "• Check balance: /wallet\n\n"
        "<b>🎁 Daily Bonus</b> — /daily\n"
        "• Claim once every 24 hours\n"
        "• Claim on consecutive days for a <b>streak bonus</b> (+10% per day, up to 7 days)\n"
        "• 7-day streak unlocks an achievement 🏅\n\n"
        "<b>🆘 Rescue</b>\n"
        "• Reached 0 chips? Send /daily for a free rescue top-up\n\n"
        "<b>🎁 Gift chips</b>\n"
        "• <code>/gift @username 500</code>\n"
        "• or reply to a player's message: <code>/gift 500</code>\n\n"
        "<b>📊 Your progress</b>\n"
        "• /card or /profile — your Career Card\n"
        "• /history — last 10 rounds\n"
        "• /leaderboard — top players",
    ),
    "cmds": (
        "📜 Commands",
        "📜 <b>All Commands</b>\n\n"
        "<b>Play</b>\n"
        "/start — Game hub (Start Game, modes, boot)\n"
        "/play_bot — Play vs bots\n"
        "/tournament — Sit-n-Go tournament\n"
        "/cancel — Cancel table &amp; refund pot\n"
        "/reload — Fix a stuck table\n\n"
        "<b>Chips &amp; Profile</b>\n"
        "/daily — Daily bonus / rescue\n"
        "/wallet — Check balance\n"
        "/gift — Send chips\n"
        "/card, /profile, /stats — Career Card\n"
        "/history — Last 10 rounds\n"
        "/leaderboard — Top 10\n\n"
        "<b>Learn</b>\n"
        "/guide — This full guide\n"
        "/rules — Short 5-page rulebook\n"
        "/help — Command list",
    ),
    "faq": (
        "❓ FAQ & Tips",
        "❓ <b>FAQ &amp; Pro Tips</b>\n\n"
        "<b>Bot says \"Activate Bot DM first\"?</b>\n"
        "Open the bot chat, press <b>START</b>, then come back and join. This lets it DM your secret cards.\n\n"
        "<b>I tapped See Cards but got nothing?</b>\n"
        "Check the bot's private chat. If you never pressed START there, do that and tap 👁️ See Cards again.\n\n"
        "<b>The table is stuck!</b>\n"
        "Send /reload. If still stuck, the host or an admin can /cancel (chips are refunded).\n\n"
        "<b>I didn't act in time?</b>\n"
        "After the turn timer you are auto-packed.\n\n"
        "<b>Why can't I press Sideshow / Show?</b>\n"
        "Sideshow: need 3+ players, you and previous player both Seen. Show: only when 2 players remain.\n\n"
        "<b>Why can't I bet blind anymore?</b>\n"
        "You reached the max blind rounds. Tap 👁️ See Cards.\n\n"
        "<b>Can I play in a group and in DM?</b>\n"
        "Group games with friends, or /play_bot anywhere.\n\n"
        "⭐ <b>Pro tips</b>\n"
        "• Play small boots while learning\n"
        "• Pack bad hands early — save chips\n"
        "• Keep an eye on the pot limit\n"
        "• Claim /daily every day!",
    ),
}

# Grid layout for the main menu.
_MENU_ROWS: list[list[str]] = [
    ["quick", "flow"],
    ["buttons", "ranks"],
    ["betting", "side"],
    ["classic", "muflis"],
    ["ak47", "hukam"],
    ["bot", "tour"],
    ["coins", "cmds"],
    ["faq"],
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
