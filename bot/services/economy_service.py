"""Virtual chips economy, user registration, daily bonus, gifting, and career stats."""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any

from database.json_manager import db

# name -> (emoji, how to unlock). Names of the first 4 are kept from older versions.
BADGES: dict[str, tuple[str, str]] = {
    "First Win": ("🥇", "Win your first round"),
    "First Trail": ("🎯", "Hit a Trail (trio)"),
    "Hot Streak (3W)": ("🔥", "Win 3 rounds in a row"),
    "Unstoppable (10W)": ("⚡", "Win 10 rounds in a row"),
    "50k Pot Winner": ("💰", "Win a pot of 50,000+"),
    "Veteran (50)": ("🎖️", "Play 50 rounds"),
    "Centurion (100)": ("🏅", "Play 100 rounds"),
    "Blind Legend": ("🕶️", "Win without ever seeing your cards"),
    "Comeback King": ("👑", "Win a round when you started with under 1,000 chips"),
    "Classic Champ": ("🃏", "Win a Classic round"),
    "Muflis Master": ("🔄", "Win a Muflis round"),
    "AK47 Ace": ("🔫", "Win an AK47 round"),
    "Hukam King": ("🎴", "Win a Hukam round"),
    "7-Day Streak": ("📅", "Claim /daily 7 days in a row"),
    "Santa's Favourite": ("🎅", "Receive a gift from Santa"),
    "Lucky Jackpot": ("🎰", "Hit the /spin jackpot"),
}

# (chips, weight)
SPIN_PRIZES: list[tuple[int, int]] = [
    (100, 30),
    (250, 25),
    (500, 20),
    (1000, 12),
    (2500, 8),
    (5000, 4),
    (10000, 1),
]
SANTA_PRIZES: list[tuple[int, int]] = [(250, 40), (500, 30), (1000, 20), (2500, 8), (5000, 2)]


def pick_weighted(prizes: list[tuple[int, int]]) -> int:
    return random.choices([p[0] for p in prizes], weights=[p[1] for p in prizes], k=1)[0]


class EconomyService:
    """Manages users, wallets, statistics, and leaderboard."""

    def __init__(self) -> None:
        self._reward_lock = asyncio.Lock()

    async def ensure_user(
        self,
        user_id: int,
        username: str | None = None,
        display_name: str | None = None,
        dm_opened: bool | None = None,
    ) -> dict[str, Any]:
        users = await db.load("users")
        wallets = await db.load("wallets")
        stats = await db.load("statistics")
        settings = await db.get_settings()

        uid = str(user_id)
        now = int(time.time())
        is_new = uid not in users

        user = users.setdefault(
            uid,
            {
                "user_id": user_id,
                "username": username or "",
                "display_name": display_name or f"Player {user_id}",
                "created_at": now,
                "last_seen": now,
                "dm_opened": False,
                "last_daily": 0,
            },
        )
        if username is not None:
            user["username"] = username
        if display_name is not None:
            user["display_name"] = display_name
        if dm_opened is not None:
            user["dm_opened"] = dm_opened
        if now - int(user.get("last_seen", 0)) >= 60:
            user["last_seen"] = now

        if uid not in wallets:
            wallets[uid] = int(settings.get("starter_chips", 10000))
        if uid not in stats:
            stats[uid] = {
                "games_played": 0,
                "games_won": 0,
                "biggest_pot": 0,
                "trails_hit": 0,
                "net_profit": 0,
                "win_streak": 0,
                "best_win_streak": 0,
                "tournaments_won": 0,
                "achievements": [],
                "history": [],
            }

        await db.save("users", users)
        await db.save("wallets", wallets)
        await db.save("statistics", stats)
        return {"user": user, "chips": wallets[uid], "stats": stats[uid], "is_new": is_new}

    async def get_chips(self, user_id: int) -> int:
        wallets = await db.load("wallets")
        if str(user_id) not in wallets:
            info = await self.ensure_user(user_id)
            return int(info["chips"])
        return int(wallets[str(user_id)])

    async def add_chips(self, user_id: int, delta: int) -> int:
        wallets = await db.load("wallets")
        uid = str(user_id)
        if uid not in wallets:
            await self.ensure_user(user_id)
            wallets = await db.load("wallets")
        new_bal = max(0, int(wallets.get(uid, 0)) + delta)
        wallets[uid] = new_bal
        await db.save("wallets", wallets)
        return new_bal

    async def set_chips(self, user_id: int, amount: int) -> int:
        wallets = await db.load("wallets")
        uid = str(user_id)
        wallets[uid] = max(0, int(amount))
        await db.save("wallets", wallets)
        return wallets[uid]

    async def claim_daily(self, user_id: int) -> tuple[bool, int, int, str]:
        """Return (success, amount_granted, new_balance, message)."""
        info = await self.ensure_user(user_id)
        users = await db.load("users")
        settings = await db.get_settings()
        uid = str(user_id)
        user = users[uid]
        now = int(time.time())
        last_daily = int(user.get("last_daily", 0))
        chips = int(info["chips"])

        # Automatic rescue top-up when chips hit 0
        if chips == 0:
            rescue = int(settings.get("rescue_chips", 1000))
            new_bal = await self.add_chips(user_id, rescue)
            return True, rescue, new_bal, f"🆘 Rescue top-up! +{rescue:,} chips granted."

        elapsed = now - last_daily
        if elapsed < 86400:
            rem = 86400 - elapsed
            hrs, m_rem = divmod(rem // 60, 60)
            return False, 0, chips, f"⏳ Daily bonus already claimed! Next in {hrs}h {m_rem}m."

        base_bonus = int(settings.get("daily_bonus_chips", 2500))
        prev_streak = int(user.get("daily_streak", 0))
        streak = (prev_streak + 1) if (0 < elapsed <= 172800) else 1
        streak = min(7, streak)
        bonus = int(base_bonus * (1.0 + 0.10 * (streak - 1)))

        user["last_daily"] = now
        user["daily_streak"] = streak
        await db.save("users", users)
        new_bal = await self.add_chips(user_id, bonus)

        if streak >= 7:
            stats_all = await db.load("statistics")
            st = stats_all.setdefault(uid, {})
            ach = set(st.get("achievements", []))
            if "7-Day Streak" not in ach:
                ach.add("7-Day Streak")
                st["achievements"] = sorted(ach)
                await db.save("statistics", stats_all)

        return True, bonus, new_bal, f"🎁 Day {streak} Daily Bonus! +{bonus:,} chips."

    async def transfer_chips(self, sender_id: int, recipient_id: int, amount: int) -> tuple[bool, str]:
        if amount <= 0:
            return False, "Amount must be positive."
        if sender_id == recipient_id:
            return False, "Cannot gift chips to yourself."
        sender_bal = await self.get_chips(sender_id)
        if sender_bal < amount:
            return False, f"Insufficient chips (you have {sender_bal:,})."
        await self.ensure_user(recipient_id)
        await self.add_chips(sender_id, -amount)
        await self.add_chips(recipient_id, amount)
        return True, f"Sent {amount:,} chips!"

    async def record_round_result(
        self,
        user_id: int,
        won: bool,
        pot: int,
        net_delta: int,
        hit_trail: bool = False,
        variation: str = "classic",
        won_blind: bool = False,
        start_chips: int | None = None,
    ) -> list[str]:
        """Record a finished round. Returns the list of NEWLY unlocked badge names."""
        if user_id < 0:
            return []
        await self.ensure_user(user_id)
        stats = await db.load("statistics")
        uid = str(user_id)
        st = stats[uid]
        st["games_played"] = int(st.get("games_played", 0)) + 1
        if won:
            st["games_won"] = int(st.get("games_won", 0)) + 1
            st["biggest_pot"] = max(int(st.get("biggest_pot", 0)), pot)
        if hit_trail:
            st["trails_hit"] = int(st.get("trails_hit", 0)) + 1
        st["net_profit"] = int(st.get("net_profit", 0)) + net_delta
        if won:
            ws = int(st.get("win_streak", 0)) + 1
            st["win_streak"] = ws
            st["best_win_streak"] = max(int(st.get("best_win_streak", 0)), ws)
        else:
            st["win_streak"] = 0

        if won:
            mw = st.setdefault("mode_wins", {})
            mw[variation] = int(mw.get(variation, 0)) + 1

        ach = set(st.get("achievements", []))
        before = set(ach)
        if won:
            ach.add("First Win")
            ach.add({"classic": "Classic Champ", "muflis": "Muflis Master", "ak47": "AK47 Ace", "hukam": "Hukam King"}.get(variation, "Classic Champ"))
            if won_blind:
                ach.add("Blind Legend")
            if start_chips is not None and start_chips < 1000:
                ach.add("Comeback King")
        if hit_trail:
            ach.add("First Trail")
        if won and pot >= 50000:
            ach.add("50k Pot Winner")
        if int(st.get("win_streak", 0)) >= 3:
            ach.add("Hot Streak (3W)")
        if int(st.get("best_win_streak", 0)) >= 10:
            ach.add("Unstoppable (10W)")
        if int(st.get("games_played", 0)) >= 50:
            ach.add("Veteran (50)")
        if int(st.get("games_played", 0)) >= 100:
            ach.add("Centurion (100)")
        st["achievements"] = sorted(ach)
        new_badges = sorted(ach - before)
        hist: list[dict[str, Any]] = st.setdefault("history", [])
        hist.append(
            {
                "ts": int(time.time()),
                "won": won,
                "pot": pot,
                "net": net_delta,
                "mode": variation,
            }
        )
        if len(hist) > 20:
            st["history"] = hist[-20:]
        await db.save("statistics", stats)
        return new_badges

    async def add_badge(self, user_id: int, name: str) -> bool:
        """Unlock a badge. Returns True only if it was newly unlocked."""
        if user_id < 0:
            return False
        await self.ensure_user(user_id)
        stats = await db.load("statistics")
        st = stats.setdefault(str(user_id), {})
        ach = set(st.get("achievements", []))
        if name in ach:
            return False
        ach.add(name)
        st["achievements"] = sorted(ach)
        await db.save("statistics", stats)
        return True

    async def claim_spin(self, user_id: int) -> tuple[bool, int, int, str]:
        """Free Lucky Spin (once per cooldown). Returns (ok, prize, balance, message)."""
        settings = await db.get_settings()
        if not settings.get("spin_enabled", True):
            return False, 0, await self.get_chips(user_id), "🚫 Lucky Spin is currently disabled."
        async with self._reward_lock:
            await self.ensure_user(user_id)
            users = await db.load("users")
            user = users[str(user_id)]
            now = int(time.time())
            cooldown = int(float(settings.get("spin_cooldown_hours", 24)) * 3600)
            elapsed = now - int(user.get("last_spin", 0))
            if elapsed < cooldown:
                rem = cooldown - elapsed
                hrs, m_rem = divmod(rem // 60, 60)
                return False, 0, await self.get_chips(user_id), f"⏳ You already spun today! Next free spin in {hrs}h {m_rem}m."
            prize = pick_weighted(SPIN_PRIZES)
            user["last_spin"] = now
            await db.save("users", users)
            bal = await self.add_chips(user_id, prize)
        msg = f"🎁 You won <b>+{prize:,}</b> chips!"
        if prize >= SPIN_PRIZES[-1][0]:
            await self.add_badge(user_id, "Lucky Jackpot")
            msg = f"🎰 <b>JACKPOT!!!</b> 🎉 +{prize:,} chips!"
        return True, prize, bal, msg

    async def grant_santa_gift(self, user_id: int) -> int:
        """Give a random Santa gift if the user is under today's cap. Returns chips (0 = none)."""
        if user_id < 0:
            return 0
        settings = await db.get_settings()
        cap = int(settings.get("santa_daily_cap", 3))
        async with self._reward_lock:
            await self.ensure_user(user_id)
            users = await db.load("users")
            user = users[str(user_id)]
            today = time.strftime("%Y-%m-%d", time.gmtime())
            if user.get("santa_day") != today:
                user["santa_day"] = today
                user["santa_count"] = 0
            if int(user.get("santa_count", 0)) >= cap:
                return 0
            user["santa_count"] = int(user.get("santa_count", 0)) + 1
            await db.save("users", users)
            amount = pick_weighted(SANTA_PRIZES)
            await self.add_chips(user_id, amount)
        await self.add_badge(user_id, "Santa's Favourite")
        return amount

    @staticmethod
    def _pair_key(a: int, b: int) -> str:
        lo, hi = (a, b) if a < b else (b, a)
        return f"{lo}:{hi}"

    async def record_rivalry(self, player_ids: list[int], winner_ids: set[int]) -> None:
        """Update head-to-head stats for every pair of human players in a finished round."""
        ids = sorted({i for i in player_ids if i > 0})
        if len(ids) < 2:
            return
        riv = await db.load("rivalry")
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                rec = riv.setdefault(self._pair_key(a, b), {"games": 0, "w": {str(a): 0, str(b): 0}})
                rec["games"] = int(rec.get("games", 0)) + 1
                a_win, b_win = a in winner_ids, b in winner_ids
                if a_win and not b_win:
                    rec["w"][str(a)] = int(rec["w"].get(str(a), 0)) + 1
                elif b_win and not a_win:
                    rec["w"][str(b)] = int(rec["w"].get(str(b), 0)) + 1
        await db.save("rivalry", riv)

    async def get_rivalry(self, a: int, b: int) -> dict[str, int]:
        riv = await db.load("rivalry")
        rec = riv.get(self._pair_key(a, b))
        if not rec:
            return {"games": 0, "a_wins": 0, "b_wins": 0, "draws": 0}
        w = rec.get("w", {})
        a_w, b_w = int(w.get(str(a), 0)), int(w.get(str(b), 0))
        games = int(rec.get("games", 0))
        return {"games": games, "a_wins": a_w, "b_wins": b_w, "draws": max(0, games - a_w - b_w)}

    async def get_leaderboard(self, limit: int = 10) -> list[dict[str, Any]]:
        users = await db.load("users")
        wallets = await db.load("wallets")
        stats = await db.load("statistics")
        rows: list[dict[str, Any]] = []
        for uid, bal in wallets.items():
            u = users.get(uid, {})
            st = stats.get(uid, {})
            rows.append(
                {
                    "user_id": int(uid),
                    "username": u.get("username", ""),
                    "display_name": u.get("display_name") or u.get("username") or f"User {uid}",
                    "chips": int(bal),
                    "games_won": int(st.get("games_won", 0)),
                    "games_played": int(st.get("games_played", 0)),
                    "biggest_pot": int(st.get("biggest_pot", 0)),
                }
            )
        rows.sort(key=lambda r: (r["chips"], r["games_won"]), reverse=True)
        return rows[:limit]

    async def find_user_by_query(self, query: str) -> dict[str, Any] | None:
        users = await db.load("users")
        q = query.strip().lstrip("@").lower()
        if q.lstrip("-").isdigit() and q in users:
            return users[q]
        for u in users.values():
            if str(u.get("username", "")).lower() == q:
                return u
        return None


economy_service = EconomyService()
