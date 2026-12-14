"""Orchestrates live Teen Patti tables, DM hand delivery, watchdog timers, and bot AI."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import random
import time
from collections import deque
from typing import Any

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.services.economy_service import BADGES, economy_service
from bot.services.media_service import media_service
from database.json_manager import db
from game_engine.bot_ai import TeenPattiBotAI
from game_engine.card_renderer import (
    render_async,
    render_player_hand_card,
    render_santa_card,
    render_showdown_card,
    render_sideshow_card,
    render_table_state,
)
from game_engine.hand_evaluator import EvaluatedHand, HandCategory, evaluate_hand
from game_engine.table_engine import Seat, ShowdownResult, TableConfig, TableState


logger = logging.getLogger("teenpatti.table")

# code -> (emoji, line shown in chat). The Santa one is only offered on Christmas theme.
EMOTES: dict[str, tuple[str, str]] = {
    "cool": ("😎", "Too easy!"),
    "mad": ("😡", "Seriously?!"),
    "lol": ("🤣", "Haha!"),
    "fire": ("🔥", "I'm on fire!"),
    "santa": ("🎅", "Ho ho ho!"),
}
EMOTE_COOLDOWN_SECONDS = 5.0


def hand_strength_hint(ev: EvaluatedHand, variation: str) -> tuple[str, str]:
    """Return (strength label, short advice) for a beginner-friendly DM hint."""
    cat = int(ev.category)
    if variation == "muflis":
        # Lower is better: a low High Card is the dream hand.
        if cat == int(HandCategory.HIGH_CARD):
            top = ev.tiebreak[0] if ev.tiebreak else 14
            if top <= 8:
                return "🔥 Monster (in Muflis)", "Very low cards — bet with confidence!"
            return "💪 Good (in Muflis)", "Low cards are good here. Keep playing."
        if cat == int(HandCategory.PAIR):
            return "🙂 Okay (in Muflis)", "A pair is mid-strength in Muflis."
        return "😬 Weak (in Muflis)", "High-ranking hands lose in Muflis. Be careful or pack."
    if cat >= int(HandCategory.PURE_SEQUENCE):
        return "🔥 Monster", "Almost unbeatable — raise and build the pot!"
    if cat == int(HandCategory.SEQUENCE):
        return "💪 Very strong", "Great hand. Bet confidently."
    if cat == int(HandCategory.COLOR):
        return "👍 Strong", "Good hand. Keep betting."
    if cat == int(HandCategory.PAIR):
        pair_rank = ev.tiebreak[0] if ev.tiebreak else 2
        if pair_rank >= 11:
            return "🙂 Decent+", "High pair. Worth playing."
        return "🤔 Medium", "Low pair. Play carefully against big raises."
    top = ev.tiebreak[0] if ev.tiebreak else 2
    if top >= 14:
        return "😐 Weak+", "Ace high only. Don't over-bet."
    return "😬 Weak", "High card only. Consider packing if the bets get big."


class TableService:
    """Manages active group/DM Teen Patti tables."""

    def __init__(self) -> None:
        self.tables: dict[str, TableState] = {}
        self.chat_to_table: dict[int, str] = {}
        self.pending_configs: dict[tuple[int, int], TableConfig] = {}
        self._watchdogs: dict[str, asyncio.Task[Any]] = {}
        self._lobby_timers: dict[str, asyncio.Task[Any]] = {}
        self._lobby_deadlines: dict[str, float] = {}
        self._table_locks: dict[str, asyncio.Lock] = {}
        self._pump_locks: dict[str, asyncio.Lock] = {}
        self._bg: set[asyncio.Task[Any]] = set()
        self.xmas: bool = True  # refreshed from settings whenever a table is shown
        self._emote_cd: dict[int, float] = {}
        self._last_table_msg: dict[str, int] = {}
        self._table_msgs: dict[str, deque[int]] = {}
        self._aux_msgs: dict[str, list[int]] = {}  # "15s left" warnings etc.
        self._bot_ais: dict[int, TeenPattiBotAI] = {
            -101: TeenPattiBotAI(personality="balanced"),
            -102: TeenPattiBotAI(personality="aggressive"),
            -103: TeenPattiBotAI(personality="tight"),
            -104: TeenPattiBotAI(personality="bluffer"),
        }
        self._ai = self._bot_ais[-101]

    def get_lock(self, table_id: str) -> asyncio.Lock:
        return self._table_locks.setdefault(table_id, asyncio.Lock())

    async def pump(self, table: TableState, coro_fn) -> None:
        """Run slow work (render/send/bot turns) one-at-a-time per table, OUTSIDE the state lock."""
        lock = self._pump_locks.setdefault(table.table_id, asyncio.Lock())
        async with lock:
            if table.table_id not in self.tables:
                return
            try:
                await coro_fn()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Table pump failed (table %s)", table.table_id)

    def spawn(self, table: TableState, coro_fn) -> None:
        """Fire-and-forget pump so button taps are answered instantly."""
        task = asyncio.create_task(self.pump(table, coro_fn))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def reload_table(self, bot: Bot, table: TableState) -> str:
        """Un-stick a table: drop stale locks/timers, redraw the board, resume bot turns."""
        tid = table.table_id
        self._cancel_watchdog(tid)
        self._table_locks[tid] = asyncio.Lock()
        self._pump_locks[tid] = asyncio.Lock()

        if table.phase == "LOBBY":
            msg = await bot.send_message(
                table.chat_id,
                self.lobby_text(table),
                parse_mode="HTML",
                reply_markup=self.lobby_keyboard(table),
            )
            table.message_id = msg.message_id
            if len(table.seats) >= 2 and not self.has_active_lobby_timer(tid):
                await self.start_lobby_countdown(bot, table, 15)
            return "lobby"

        if table.phase in ("PLAYING", "SIDESHOW"):
            table.turn_started_at = time.monotonic()

            async def _resume() -> None:
                await self.publish_table_state(bot, table)
                await self._maybe_run_bot_turn(bot, table)

            self.spawn(table, _resume)
            return "game"

        await self.cleanup_table(tid)
        return "closed"

    def get_table_by_chat(self, chat_id: int) -> TableState | None:
        tid = self.chat_to_table.get(chat_id)
        if not tid:
            return None
        return self.tables.get(tid)

    def get_table(self, table_id: str) -> TableState | None:
        return self.tables.get(table_id)

    async def ensure_dm_open(self, bot: Bot, user_id: int) -> bool:
        if user_id < 0:
            return True
        try:
            await bot.send_chat_action(chat_id=user_id, action="typing")
            return True
        except Exception:
            return False

    def emote_row(self, table: TableState) -> list[InlineKeyboardButton]:
        codes = [c for c in EMOTES if c != "santa" or self.xmas]
        return [
            InlineKeyboardButton(text=EMOTES[c][0], callback_data=f"tp:emo:{table.table_id}:{c}")
            for c in codes
        ]

    async def send_emote(self, bot: Bot, table: TableState, user_id: int, code: str, name: str) -> str | None:
        """Post a quick reaction in the group. Returns an error text, or None on success."""
        settings = await db.get_settings()
        if not settings.get("table_emotes_enabled", True):
            return "Emotes are disabled."
        if code not in EMOTES:
            return "Unknown emote."
        if table.get_seat(user_id) is None:
            return "Only seated players can use emotes."
        now = time.monotonic()
        if now - self._emote_cd.get(user_id, 0.0) < EMOTE_COOLDOWN_SECONDS:
            return "Slow down! Try again in a few seconds."
        self._emote_cd[user_id] = now
        emoji, line = EMOTES[code]
        try:
            msg = await bot.send_message(
                table.chat_id,
                f"{emoji} <b>{html.escape(name)}</b>: {line}",
                parse_mode="HTML",
            )
            self._delete_later(bot, table.chat_id, msg.message_id, delay=20.0)
        except Exception:
            return "Couldn't send the emote."
        return None

    def lobby_keyboard(self, table: TableState) -> InlineKeyboardMarkup:
        tid = table.table_id
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🪑 Join Table", callback_data=f"tp:join:{tid}"),
                    InlineKeyboardButton(text="🚪 Leave", callback_data=f"tp:leave:{tid}"),
                ],
                [
                    InlineKeyboardButton(text="▶️ Force Start", callback_data=f"tp:start:{tid}"),
                    InlineKeyboardButton(text="❌ Cancel", callback_data=f"tp:cancel:{tid}"),
                ],
            ]
        )

    def gameplay_keyboard(self, table: TableState) -> InlineKeyboardMarkup | None:
        cur = table.current_seat
        if cur is None or table.phase != "PLAYING":
            return None
        tid = table.table_id
        call_amt = table.required_call_amount(cur)
        raise_amt = table.raise_amount(cur)

        row1: list[InlineKeyboardButton] = []
        if cur.status == "BLIND":
            row1.append(InlineKeyboardButton(text="👁️ See Cards", callback_data=f"tp:see:{tid}"))
            if table.can_bet_blind(cur):
                row1.append(InlineKeyboardButton(text=f"🕶️ Blind ({call_amt:,})", callback_data=f"tp:call:{tid}"))
                if cur.chips >= raise_amt:
                    row1.append(InlineKeyboardButton(text=f"⬆️ Raise ({raise_amt:,})", callback_data=f"tp:raise:{tid}"))
        else:
            lbl = f"🔥 All-In ({cur.chips:,})" if cur.chips < call_amt else f"💰 Chaal ({call_amt:,})"
            row1.append(InlineKeyboardButton(text=lbl, callback_data=f"tp:call:{tid}"))
            if cur.chips >= raise_amt:
                row1.append(InlineKeyboardButton(text=f"⬆️ Raise ({raise_amt:,})", callback_data=f"tp:raise:{tid}"))

        row2: list[InlineKeyboardButton] = [
            InlineKeyboardButton(text="🏳️ Pack", callback_data=f"tp:pack:{tid}"),
        ]
        can_ss, _ = table.can_request_sideshow(cur.user_id)
        if can_ss:
            row2.append(InlineKeyboardButton(text="🤝 Sideshow", callback_data=f"tp:sideshow:{tid}"))
        can_sh, _ = table.can_show(cur.user_id)
        if can_sh:
            row2.append(InlineKeyboardButton(text="🃏 Show", callback_data=f"tp:show:{tid}"))

        return InlineKeyboardMarkup(inline_keyboard=[row1, row2, self.emote_row(table)])

    def sideshow_keyboard(self, table: TableState) -> InlineKeyboardMarkup:
        tid = table.table_id
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ Accept Sideshow", callback_data=f"tp:ss_yes:{tid}"),
                    InlineKeyboardButton(text="❌ Decline", callback_data=f"tp:ss_no:{tid}"),
                ],
                self.emote_row(table),
            ]
        )

    def lobby_text(self, table: TableState) -> str:
        head = "🎄 <b>CHRISTMAS TEEN PATTI LOBBY</b> 🎅" if self.xmas else "🃏 <b>TEEN PATTI LOBBY</b>"
        lines = [
            f"{head}  |  Mode: <b>{table.config.variation.upper()}</b>",
            f"🪙 Boot: <b>{table.config.boot_amount:,}</b>  •  Pot Limit: <b>{table.config.pot_limit:,}</b>"
            if table.config.pot_limit > 0
            else f"🪙 Boot: <b>{table.config.boot_amount:,}</b>  •  Pot Limit: <b>No Limit</b>",
            f"💰 Projected Starting Pot: <b>{table.projected_starting_pot():,}</b>"
            + (f"  (🌱 Seed {table.config.seed_pot:,})" if table.config.seed_pot > 0 else ""),
            f"👥 Seated ({len(table.seats)}/8):",
        ]
        for i, s in enumerate(table.seats, start=1):
            tag = "🤖" if s.is_bot else "👤"
            lines.append(f"  {i}. {tag} <b>{html.escape(s.display_name)}</b> ({s.chips:,} 🪙)")
        if len(table.seats) < 2:
            lines.append("\n<i>Waiting for at least 2 players...</i>")
        else:
            rem = self.remaining_lobby_seconds(table.table_id)
            if rem > 0:
                lines.append(f"\n⏳ Match auto-starts in <b>{rem}s</b> (or tap Force Start)")
        return "\n".join(lines)

    def remaining_lobby_seconds(self, table_id: str) -> int:
        deadline = self._lobby_deadlines.get(table_id)
        if not deadline:
            return 0
        return max(0, int(deadline - time.monotonic()))

    def has_active_lobby_timer(self, table_id: str) -> bool:
        task = self._lobby_timers.get(table_id)
        return bool(task and not task.done())

    async def sync_active_db(self, table: TableState) -> None:
        tables = await db.load("active_tables")
        tables[table.table_id] = {
            "table_id": table.table_id,
            "chat_id": table.chat_id,
            "creator_id": table.creator_id,
            "phase": table.phase,
            "status": "finished" if table.phase in ("FINISHED", "CANCELLED") else "active",
            "pot": table.pot,
            "players": len(table.seats),
            "variation": table.config.variation,
            "boot": table.config.boot_amount,
        }
        await db.save("active_tables", tables)

    async def start_lobby_countdown(self, bot: Bot, table: TableState, seconds: int) -> None:
        self._cancel_lobby_timer(table.table_id)
        self._lobby_deadlines[table.table_id] = time.monotonic() + seconds

        async def _timer() -> None:
            try:
                await asyncio.sleep(seconds)
                self._lobby_deadlines.pop(table.table_id, None)
                if table.phase == "LOBBY" and len(table.seats) >= 2:
                    await self.pump(table, lambda: self.begin_round(bot, table))
            except asyncio.CancelledError:
                pass

        self._lobby_timers[table.table_id] = asyncio.create_task(_timer())

    def _cancel_lobby_timer(self, table_id: str) -> None:
        self._lobby_deadlines.pop(table_id, None)
        task = self._lobby_timers.pop(table_id, None)
        if task and not task.done():
            task.cancel()

    def _cancel_watchdog(self, table_id: str) -> None:
        task = self._watchdogs.pop(table_id, None)
        # Never cancel the watchdog that is currently running (it is the one re-arming us):
        # that was silently aborting the turn hand-off and leaving tables stuck.
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _arm_sideshow_watchdog(self, bot: Bot, table: TableState) -> None:
        self._cancel_watchdog(table.table_id)
        timeout = max(15, table.config.turn_timeout_seconds)

        async def _watch_ss() -> None:
            try:
                req = table.pending_sideshow
                if req is None or table.phase != "SIDESHOW":
                    return
                await asyncio.sleep(timeout)
                if table.phase == "SIDESHOW" and table.pending_sideshow == req:
                    async with self.get_lock(table.table_id):
                        if table.phase != "SIDESHOW" or table.pending_sideshow != req:
                            return
                        res = table.respond_sideshow(req.target_id, accept=False)
                    await self.pump(table, lambda: self.handle_post_action(bot, table, res))
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Sideshow watchdog failed")

        self._watchdogs[table.table_id] = asyncio.create_task(_watch_ss())
    def _arm_watchdog(self, bot: Bot, table: TableState) -> None:
        self._cancel_watchdog(table.table_id)
        timeout = max(15, table.config.turn_timeout_seconds)

        async def _watch() -> None:
            try:
                cur = table.current_seat
                if cur is None or table.phase != "PLAYING":
                    return
                if timeout > 15:
                    await asyncio.sleep(timeout - 15)
                    if table.phase == "PLAYING" and table.current_seat == cur:
                        with contextlib.suppress(Exception):
                            warn = await bot.send_message(
                                table.chat_id,
                                f"⏳ <b>15s left</b> for {self._mention_html(cur)}!",
                                parse_mode="HTML",
                            )
                            self._aux_msgs.setdefault(table.table_id, []).append(warn.message_id)
                    await asyncio.sleep(15)
                else:
                    await asyncio.sleep(timeout)

                async with self.get_lock(table.table_id):
                    if table.phase != "PLAYING" or table.current_seat != cur:
                        return
                    res = table.pack(cur.user_id, timed_out=True)
                await self.pump(table, lambda: self.handle_post_action(bot, table, res))
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Turn watchdog failed")

        self._watchdogs[table.table_id] = asyncio.create_task(_watch())

    def _mention_html(self, seat: Seat) -> str:
        safe_name = html.escape(seat.display_name or "Player")
        if seat.is_bot or seat.user_id < 0:
            return f"<b>{safe_name}</b>"
        return f"<a href='tg://user?id={seat.user_id}'>{safe_name}</a>"

    async def _collect_avatars(self, bot: Bot, table: TableState) -> dict[int, bytes | None]:
        seats = table.seats[:8]
        results = await asyncio.gather(
            *(media_service.get_avatar_bytes(bot, s.user_id) for s in seats),
            return_exceptions=True,
        )
        return {
            s.user_id: (res if isinstance(res, bytes) else None)
            for s, res in zip(seats, results)
        }

    async def begin_round(self, bot: Bot, table: TableState) -> None:
        self._cancel_lobby_timer(table.table_id)
        # Refresh chips from wallets before deducting boot
        for s in table.seats:
            if not s.is_bot:
                s.chips = await economy_service.get_chips(s.user_id)

        table.start_round()
        # Deduct boot/seed from persistent wallets
        for s in table.seats:
            if not s.is_bot:
                await economy_service.set_chips(s.user_id, s.chips)

        await self.sync_active_db(table)
        await self.publish_table_state(bot, table)
        await self._maybe_run_bot_turn(bot, table)

    async def publish_table_state(self, bot: Bot, table: TableState) -> None:
        settings = await db.get_settings()
        quality = min(80, int(settings.get("card_render_quality", 80)))
        xmas = bool(settings.get("christmas_theme", True))
        self.xmas = xmas
        avatars = await self._collect_avatars(bot, table)
        img_bytes = await render_async(render_table_state, table, avatars, quality, xmas)

        cur = table.current_seat
        rem_s = max(0, int(table.config.turn_timeout_seconds - (time.monotonic() - table.turn_started_at)))
        if table.phase == "SIDESHOW" and table.pending_sideshow is not None:
            tgt = table.get_seat(table.pending_sideshow.target_id)
            turn_line = f"🤝 {self._mention_html(tgt)} — accept or decline Sideshow ({rem_s}s)!" if tgt else ""
        else:
            turn_line = f"⏳ Turn: {self._mention_html(cur)} ({rem_s}s)" if cur else ""
        limit = table.config.pot_limit
        pot_txt = f"{table.pot:,} / {limit:,}" if limit > 0 else f"{table.pot:,}"
        icon = "🎄" if xmas else "🃏"
        caption = (
            f"{icon} <b>Teen Patti ({table.config.variation.upper()})</b>  •  Pot: <b>{pot_txt}</b>\n"
            f"{table.last_action_text}\n{turn_line}"
        )
        kb = self.sideshow_keyboard(table) if table.phase == "SIDESHOW" else self.gameplay_keyboard(table)
        prev_msg_id = self._last_table_msg.get(table.table_id)
        sent = await media_service.send_scene(bot, table.chat_id, img_bytes, caption, reply_markup=kb, filename="table.jpg")
        if sent is None:  # transient network error: retry once so players never lose their buttons
            sent = await media_service.send_scene(bot, table.chat_id, img_bytes, caption, reply_markup=kb, filename="table.jpg")
        if sent is not None:
            self._last_table_msg[table.table_id] = sent.message_id
            if settings.get("auto_delete_old_tables", True):
                self._track_table_msg(bot, table, sent.message_id)

        if table.phase == "PLAYING" and cur and not cur.is_bot:
            self._arm_watchdog(bot, table)
        elif table.phase == "SIDESHOW" and table.pending_sideshow is not None:
            target = table.get_seat(table.pending_sideshow.target_id)
            if target and not target.is_bot:
                self._arm_sideshow_watchdog(bot, table)
            else:
                self._cancel_watchdog(table.table_id)
        else:
            self._cancel_watchdog(table.table_id)

    def _track_table_msg(self, bot: Bot, table: TableState, message_id: int, keep: int = 3) -> None:
        """Keep the last `keep` table pictures; once a newer one exists, gently delete
        just the oldest one (a short delay, one at a time) instead of flicker-deleting."""
        q = self._table_msgs.setdefault(table.table_id, deque())
        q.append(message_id)
        while len(q) > keep:
            self._delete_later(bot, table.chat_id, q.popleft(), delay=2.0)

    def _purge_table_messages(self, bot: Bot, table: TableState, keep_id: int | None = None) -> None:
        """Delete every message this table produced (lobby, table pictures, timer warnings)
        except `keep_id` (the final result). Deletions are staggered to avoid flood limits."""
        ids: list[int] = []
        if table.message_id:
            ids.append(table.message_id)
        ids.extend(self._table_msgs.get(table.table_id, ()))
        ids.extend(self._aux_msgs.get(table.table_id, ()))
        seen: set[int] = set()
        n = 0
        for mid in ids:
            if mid in seen or mid == keep_id:
                continue
            seen.add(mid)
            self._delete_later(bot, table.chat_id, mid, delay=0.3 + 0.25 * n)
            n += 1

    def _delete_later(self, bot: Bot, chat_id: int, message_id: int, delay: float = 0.0) -> None:
        async def _del() -> None:
            if delay:
                await asyncio.sleep(delay)
            with contextlib.suppress(Exception):
                await bot.delete_message(chat_id=chat_id, message_id=message_id)

        task = asyncio.create_task(_del())
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def send_dm_hand(self, bot: Bot, table: TableState, seat: Seat) -> bool:
        if seat.is_bot:
            return True
        settings = await db.get_settings()
        quality = min(80, int(settings.get("card_render_quality", 80)))
        chaal = table.required_call_amount(seat)
        img_bytes = await render_async(
            render_player_hand_card,
            seat.cards,
            table.config.variation,
            table.pot,
            chaal,
            table.hukam_card,
            seat.display_name,
            quality,
        )
        cards_txt = "  ".join(c.display for c in seat.cards)
        hukam_rank = table.hukam_card.rank if table.hukam_card else None
        ev = evaluate_hand(seat.cards, table.config.variation, hukam_rank)
        strength, advice = hand_strength_hint(ev, table.config.variation)
        caption = (
            f"🔐 <b>Your Secret Hand</b> ({table.config.variation.upper()})\n"
            f"Cards: <b>{cards_txt}</b>\n"
            f"💡 You have: <b>{ev.label}</b>\n"
            f"📊 Strength: <b>{strength}</b>\n"
            f"<i>{advice}</i>\n"
            f"Pot: <b>{table.pot:,}</b>  •  Chaal: <b>{chaal:,}</b>"
        )
        msg = await media_service.send_scene(bot, seat.user_id, img_bytes, caption, filename="hand.jpg")
        return msg is not None

    async def send_sideshow_duel_dms(self, bot: Bot, table: TableState, res: dict[str, Any]) -> None:
        if not res.get("sideshow_accepted"):
            return
        req = table.get_seat(res["requester_id"])
        tgt = table.get_seat(res["target_id"])
        if not req or not tgt:
            return
        winner_side = "target" if res["loser_id"] == req.user_id else "requester"
        settings = await db.get_settings()
        quality = min(80, int(settings.get("card_render_quality", 80)))
        req_av, tgt_av = await asyncio.gather(
            media_service.get_avatar_bytes(bot, req.user_id),
            media_service.get_avatar_bytes(bot, tgt.user_id),
        )
        img_bytes = await render_async(
            render_sideshow_card,
            req.display_name,
            req.cards,
            res["eval_requester"],
            tgt.display_name,
            tgt.cards,
            res["eval_target"],
            winner_side,
            table.config.variation,
            table.hukam_card,
            quality,
            req_av,
            tgt_av,
        )
        caption = f"⚔️ <b>Sideshow Result</b>\n{table.last_action_text}"
        for seat in (req, tgt):
            if not seat.is_bot:
                await media_service.send_scene(bot, seat.user_id, img_bytes, caption, filename="sideshow.jpg")

    async def handle_post_action(self, bot: Bot, table: TableState, res: dict[str, Any]) -> None:
        # Sync human wallets for any bets placed
        for s in table.seats:
            if not s.is_bot:
                await economy_service.set_chips(s.user_id, s.chips)

        if res.get("finished") and res.get("showdown"):
            await self._finalize_showdown(bot, table, res["showdown"])
            return

        await self.publish_table_state(bot, table)
        await self._maybe_run_bot_turn(bot, table)

    async def _finalize_showdown(self, bot: Bot, table: TableState, result: ShowdownResult) -> None:
        self._cancel_watchdog(table.table_id)
        settings = await db.get_settings()
        quality = min(80, int(settings.get("card_render_quality", 80)))
        xmas = bool(settings.get("christmas_theme", True))
        avatars = await self._collect_avatars(bot, table)
        img_bytes = await render_async(render_showdown_card, table, result, avatars, quality, xmas)

        # Persist wallet payouts & career stats
        badge_lines: list[str] = []
        for s in table.seats:
            if s.is_bot:
                continue
            await economy_service.set_chips(s.user_id, s.chips)
            won = s.user_id in result.winners
            payout = result.payouts.get(s.user_id, 0)
            net = payout - s.total_bet
            ev = result.hand_evals.get(s.user_id)
            hit_trail = bool(ev and ev.category == HandCategory.TRAIL)
            new_badges = await economy_service.record_round_result(
                s.user_id,
                won=won,
                pot=result.total_pot,
                net_delta=net,
                hit_trail=hit_trail,
                variation=table.config.variation,
                won_blind=bool(won and s.status == "BLIND"),
                start_chips=s.chips - payout + s.total_bet,
            )
            for b in new_badges:
                emoji = BADGES.get(b, ("🏅", ""))[0]
                badge_lines.append(f"{emoji} <b>{html.escape(s.display_name)}</b> unlocked <b>{b}</b>!")

        winners_str = ", ".join(html.escape(s.display_name) for s in table.seats if s.user_id in result.winners)
        hukam_rank = table.hukam_card.rank if table.hukam_card else None
        hand_lines: list[str] = []
        for s in table.seats:
            if len(s.cards) != 3:
                continue
            cards_str = " ".join(c.display for c in s.cards)
            ev = result.hand_evals.get(s.user_id) or evaluate_hand(s.cards, table.config.variation, hukam_rank)
            tag = "🏆" if s.user_id in result.winners else ("🏳️" if s.status == "PACKED" else "•")
            hand_lines.append(f"{tag} <b>{html.escape(s.display_name)}</b>: <code>{cards_str}</code> (<i>{ev.label}</i>)")

        pay_lines = ""
        if len(result.winners) > 1:
            by_id = {x.user_id: x for x in table.seats}
            pay_lines = "💵 " + "  •  ".join(
                f"{html.escape(by_id[uid].display_name)} <b>+{result.payouts.get(uid, 0):,}</b>"
                for uid in result.winners
                if uid in by_id
            ) + "\n"
        trophy = "🎄🏆" if xmas else "🏆"
        caption = (
            f"{trophy} <b>SHOWDOWN WINNER: {winners_str}</b>\n"
            f"💰 Pot Won: <b>{result.total_pot:,} 🪙</b>  •  <i>{result.reason}</i>\n"
            f"{pay_lines}\n"
            + "\n".join(hand_lines)
        )
        prev_msg_id = self._last_table_msg.get(table.table_id)
        bot_count = sum(1 for x in table.seats if x.is_bot)
        boot_v, var_v = table.config.boot_amount, table.config.variation
        rows = []
        if bot_count:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🤖 Rematch vs Bots ({boot_v:,} {var_v.upper()})",
                        callback_data=f"tp:rematch:{boot_v}:{var_v}:{bot_count}",
                    )
                ]
            )
            rows.append([InlineKeyboardButton(text="🎛️ Change Mode", callback_data=f"bm:menu:{boot_v}:{bot_count}")])
        else:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🔄 Play Again ({boot_v:,} {var_v.upper()})",
                        callback_data=f"tp:rebet:{boot_v}:{var_v}",
                    )
                ]
            )
        rebet_kb = InlineKeyboardMarkup(inline_keyboard=rows)
        sent_final = await media_service.send_scene(
            bot, table.chat_id, img_bytes, caption, reply_markup=rebet_kb, filename="showdown.jpg"
        )
        if settings.get("auto_delete_old_tables", True):
            # Only the final result stays in the chat: clear lobby + all table pictures + warnings.
            self._purge_table_messages(bot, table, keep_id=sent_final.message_id if sent_final else None)
        try:
            await self._post_round_extras(bot, table, result, badge_lines, settings, xmas)
        except Exception:
            logger.exception("Post-round extras failed (table %s)", table.table_id)
        await self.cleanup_table(table.table_id)

    async def _post_round_extras(
        self,
        bot: Bot,
        table: TableState,
        result: ShowdownResult,
        badge_lines: list[str],
        settings: dict[str, Any],
        xmas: bool,
    ) -> None:
        """Rivalry stats, badge announcements and the random Santa gift."""
        humans = [s for s in table.seats if not s.is_bot and len(s.cards) == 3]
        await economy_service.record_rivalry([s.user_id for s in humans], set(result.winners))

        if badge_lines:
            with contextlib.suppress(Exception):
                bmsg = await bot.send_message(table.chat_id, "\n".join(badge_lines), parse_mode="HTML")
                if settings.get("auto_delete_old_tables", True):
                    self._delete_later(bot, table.chat_id, bmsg.message_id, delay=60.0)

        if not (xmas and settings.get("santa_gifts_enabled", True) and humans):
            return
        chance = float(settings.get("santa_gift_chance", 0.25))
        if random.random() >= chance:
            return
        lucky = random.choice(humans)
        amount = await economy_service.grant_santa_gift(lucky.user_id)
        if amount <= 0:
            return
        quality = min(80, int(settings.get("card_render_quality", 80)))
        img = await render_async(render_santa_card, lucky.display_name, amount, quality)
        caption = (
            f"🎅 <b>Ho Ho Ho!</b> Santa dropped a gift for "
            f"<a href='tg://user?id={lucky.user_id}'>{html.escape(lucky.display_name)}</a>!\n"
            f"🎁 <b>+{amount:,}</b> 🪙 added to your wallet. Merry Christmas! 🎄"
        )
        sent = await media_service.send_scene(bot, table.chat_id, img, caption, filename="santa.jpg")
        if sent is not None and settings.get("auto_delete_old_tables", True):
            self._delete_later(bot, table.chat_id, sent.message_id, delay=90.0)

    async def _maybe_run_bot_turn(self, bot: Bot, table: TableState) -> None:
        while table.phase in ("PLAYING", "SIDESHOW"):
            if table.phase == "SIDESHOW" and table.pending_sideshow is not None:
                target = table.get_seat(table.pending_sideshow.target_id)
                if target is None or not target.is_bot:
                    return
                await asyncio.sleep(random.uniform(0.3, 0.6))
                if table.phase != "SIDESHOW" or table.pending_sideshow is None or table.table_id not in self.tables:
                    return
                ai = self._bot_ais.get(target.user_id, self._ai)
                accept = ai.decide_sideshow_response(table, target)
                res = table.respond_sideshow(target.user_id, accept=accept)
                await self.send_sideshow_duel_dms(bot, table, res)
                if res.get("finished") and res.get("showdown"):
                    await self._finalize_showdown(bot, table, res["showdown"])
                    return
                await self.publish_table_state(bot, table)
                continue

            cur = table.current_seat
            if cur is None or not cur.is_bot:
                return

            await asyncio.sleep(random.uniform(0.3, 0.7))
            if table.phase != "PLAYING" or table.current_seat != cur or table.table_id not in self.tables:
                return
            ai = self._bot_ais.get(cur.user_id, self._ai)
            try:
                action, kwargs = ai.decide_action(table, cur)
            except Exception:
                logger.exception("Bot AI decision failed; packing")
                action, kwargs = "pack", {}
            if action == "see":
                table.see_cards(cur.user_id)
                await self.publish_table_state(bot, table)
                continue
            elif action == "blind" or action == "chaal":
                try:
                    res = table.bet(cur.user_id, is_raise=kwargs.get("is_raise", False))
                except ValueError:
                    res = table.pack(cur.user_id)
            elif action == "pack":
                res = table.pack(cur.user_id)
            elif action == "show":
                try:
                    res = table.request_show(cur.user_id)
                except ValueError:
                    res = table.pack(cur.user_id)
            elif action == "sideshow":
                table.request_sideshow(cur.user_id)
                await self.publish_table_state(bot, table)
                continue
            else:
                res = table.pack(cur.user_id)

            for s in table.seats:
                if not s.is_bot:
                    await economy_service.set_chips(s.user_id, s.chips)
            if res.get("finished") and res.get("showdown"):
                await self._finalize_showdown(bot, table, res["showdown"])
                return
            await self.publish_table_state(bot, table)

    async def cancel_and_refund(self, table_id: str) -> bool:
        table = self.tables.get(table_id)
        if not table:
            return False
        self._cancel_lobby_timer(table_id)
        self._cancel_watchdog(table_id)
        if table.phase in ("PLAYING", "SIDESHOW"):
            for s in table.seats:
                if not s.is_bot:
                    await economy_service.add_chips(s.user_id, s.total_bet)
        table.phase = "CANCELLED"
        await self.cleanup_table(table_id)
        return True

    async def cleanup_table(self, table_id: str) -> None:
        self._cancel_lobby_timer(table_id)
        self._cancel_watchdog(table_id)
        self._table_locks.pop(table_id, None)
        self._pump_locks.pop(table_id, None)
        self._last_table_msg.pop(table_id, None)
        self._table_msgs.pop(table_id, None)
        self._aux_msgs.pop(table_id, None)
        table = self.tables.pop(table_id, None)
        if table:
            if self.chat_to_table.get(table.chat_id) == table_id:
                self.chat_to_table.pop(table.chat_id, None)
            await self.sync_active_db(table)
            await db.clear_finished_tables()


table_service = TableService()
