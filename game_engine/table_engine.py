"""Teen Patti table state machine: Boot, Seed Pot, Blind/Seen, All-In Side Pots, Sideshow, Show."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from game_engine.cards import Card, Deck
from game_engine.hand_evaluator import EvaluatedHand, HandCategory, Variation, evaluate_hand

SeatStatus = Literal["BLIND", "SEEN", "PACKED", "ALL_IN"]
TablePhase = Literal["CONFIG", "LOBBY", "PLAYING", "SIDESHOW", "SHOWDOWN", "FINISHED", "CANCELLED"]


@dataclass(slots=True)
class TableConfig:
    boot_amount: int = 100
    seed_pot: int = 0
    variation: Variation = "classic"
    max_chaal_multiplier: int = 32
    pot_limit_multiplier: int = 128  # 0 = No Limit
    max_blind_rounds: int = 4        # 0 = Unlimited
    turn_timeout_seconds: int = 45
    sideshow_enabled: bool = True
    allow_blind_show: bool = False
    action_classic_deal: bool = False

    @property
    def max_chaal(self) -> int:
        return self.boot_amount * self.max_chaal_multiplier

    @property
    def pot_limit(self) -> int:
        if self.pot_limit_multiplier <= 0:
            return 0
        return self.boot_amount * self.pot_limit_multiplier


@dataclass(slots=True)
class Seat:
    user_id: int
    username: str
    display_name: str
    chips: int
    is_bot: bool = False
    cards: list[Card] = field(default_factory=list)
    status: SeatStatus = "BLIND"
    total_bet: int = 0
    current_round_bet: int = 0
    blind_rounds_played: int = 0

    @property
    def is_contender(self) -> bool:
        return self.status != "PACKED"

    @property
    def can_act(self) -> bool:
        return self.status in ("BLIND", "SEEN")


@dataclass(slots=True)
class SideshowRequest:
    requester_id: int
    target_id: int
    created_at: float = field(default_factory=time.monotonic)


@dataclass(slots=True)
class ShowdownResult:
    winners: list[int]
    payouts: dict[int, int]
    hand_evals: dict[int, EvaluatedHand]
    reason: str
    total_pot: int


@dataclass(slots=True)
class TableState:
    table_id: str
    chat_id: int
    creator_id: int
    config: TableConfig
    phase: TablePhase = "LOBBY"
    seats: list[Seat] = field(default_factory=list)
    pot: int = 0
    current_stake: int = 0
    round_number: int = 0
    turn_index: int = 0
    hukam_card: Card | None = None
    pending_sideshow: SideshowRequest | None = None
    last_action_text: str = "Waiting for players..."
    message_id: int | None = None
    created_at: float = field(default_factory=time.time)
    turn_started_at: float = field(default_factory=time.monotonic)
    showdown_result: ShowdownResult | None = None
    _deck: Deck | None = field(default=None, repr=False)

    @classmethod
    def create(
        cls,
        chat_id: int,
        creator_id: int,
        config: TableConfig | None = None,
        table_id: str | None = None,
    ) -> TableState:
        cfg = config or TableConfig()
        return cls(
            table_id=table_id or uuid.uuid4().hex[:10],
            chat_id=chat_id,
            creator_id=creator_id,
            config=cfg,
            current_stake=cfg.boot_amount,
        )

    def get_seat(self, user_id: int) -> Seat | None:
        for s in self.seats:
            if s.user_id == user_id:
                return s
        return None

    @property
    def contenders(self) -> list[Seat]:
        return [s for s in self.seats if s.is_contender]

    @property
    def active_actors(self) -> list[Seat]:
        return [s for s in self.seats if s.can_act]

    @property
    def current_seat(self) -> Seat | None:
        if not self.seats or self.phase not in ("PLAYING", "SIDESHOW"):
            return None
        if 0 <= self.turn_index < len(self.seats):
            return self.seats[self.turn_index]
        return None

    def projected_starting_pot(self) -> int:
        return len(self.seats) * self.config.boot_amount + self.config.seed_pot

    def join_seat(
        self,
        user_id: int,
        username: str,
        display_name: str,
        chips: int,
        is_bot: bool = False,
    ) -> Seat:
        if self.phase != "LOBBY":
            raise ValueError("Table is not in lobby phase")
        if self.get_seat(user_id) is not None:
            raise ValueError("Already seated at this table")
        if len(self.seats) >= 8:
            raise ValueError("Table is full (max 8 players)")

        required = self.config.boot_amount
        if user_id == self.creator_id and self.config.seed_pot > 0:
            required += self.config.seed_pot
        if chips < required:
            raise ValueError(f"Insufficient chips: need {required:,}, have {chips:,}")

        seat = Seat(
            user_id=user_id,
            username=username,
            display_name=display_name,
            chips=chips,
            is_bot=is_bot,
        )
        self.seats.append(seat)
        return seat

    def leave_seat(self, user_id: int) -> Seat | None:
        if self.phase != "LOBBY":
            raise ValueError("Cannot leave after game started; use Pack instead")
        seat = self.get_seat(user_id)
        if seat is None:
            return None
        self.seats.remove(seat)
        return seat

    def start_round(self) -> None:
        if len(self.seats) < 2:
            raise ValueError("Need at least 2 players to start")

        self.round_number += 1
        self.phase = "PLAYING"
        self.pot = 0
        self.current_stake = self.config.boot_amount
        self.pending_sideshow = None
        self.showdown_result = None
        self._deck = Deck(shuffle=True)

        # Collect Boot from every seated player
        for seat in self.seats:
            boot = min(seat.chips, self.config.boot_amount)
            seat.chips -= boot
            seat.total_bet = boot
            seat.current_round_bet = boot
            seat.blind_rounds_played = 0
            seat.status = "ALL_IN" if seat.chips == 0 else "BLIND"
            self.pot += boot

        # Deal 3 cards per seat (with symmetric action-board sampling in Classic if enabled)
        if self.config.action_classic_deal and self.config.variation == "classic":
            self._deal_action_classic()
        else:
            for seat in self.seats:
                seat.cards = self._deck.deal(3)

        # Collect optional creator seed_pot
        if self.config.seed_pot > 0:
            creator_seat = self.get_seat(self.creator_id)
            if creator_seat is not None and creator_seat.chips >= self.config.seed_pot:
                creator_seat.chips -= self.config.seed_pot
                self.pot += self.config.seed_pot
            elif creator_seat is not None:
                seed = creator_seat.chips
                creator_seat.chips = 0
                self.pot += seed

        if self.config.variation == "hukam":
            self.hukam_card = self._deck.deal_one()
        else:
            self.hukam_card = None

        self.turn_index = 0
        self._ensure_valid_turn_index()
        self.turn_started_at = time.monotonic()
        self.last_action_text = (
            f"Round #{self.round_number} started! Boot {self.config.boot_amount:,} collected."
        )

    def _deal_action_classic(self, max_attempts: int = 60) -> None:
        """100% fair symmetric rejection sampling for exciting multi-hand Classic deals.

        Evaluates only the symmetric multiset of hand categories across all seats (never
        favoring any seat, user ID, or bot) so 2-3 players get competing strong hands
        (Pair+ / Color+ / Sequence+ / Trail) while using a real 52-card deck.
        """
        n_seats = len(self.seats)
        min_strong = min(2, n_seats)
        min_premium = 2 if n_seats >= 4 else 1

        best_score = (-1, -1)
        best_hands: list[list[Card]] = []
        best_deck: Deck | None = None

        for _ in range(max_attempts):
            deck = Deck(shuffle=True)
            hands = [deck.deal(3) for _ in range(n_seats)]
            cats = [evaluate_hand(h, "classic").category for h in hands]
            premium_cnt = sum(1 for c in cats if c >= HandCategory.COLOR)
            strong_cnt = sum(1 for c in cats if c >= HandCategory.PAIR)

            score = (premium_cnt, strong_cnt)
            if score > best_score:
                best_score = score
                best_hands = hands
                best_deck = deck

            if strong_cnt >= min_strong and premium_cnt >= min_premium:
                break

        if best_deck is not None:
            self._deck = best_deck
        for seat, hand in zip(self.seats, best_hands):
            seat.cards = hand

    def _ensure_valid_turn_index(self) -> None:
        n = len(self.seats)
        for offset in range(n):
            idx = (self.turn_index + offset) % n
            if self.seats[idx].can_act:
                self.turn_index = idx
                return

    def _advance_turn(self) -> None:
        n = len(self.seats)
        for offset in range(1, n + 1):
            idx = (self.turn_index + offset) % n
            if self.seats[idx].can_act:
                self.turn_index = idx
                self.turn_started_at = time.monotonic()
                return

    def required_call_amount(self, seat: Seat) -> int:
        if seat.status == "BLIND":
            return min(self.current_stake, self.config.max_chaal)
        return min(self.current_stake * 2, self.config.max_chaal)

    def raise_amount(self, seat: Seat) -> int:
        if seat.status == "BLIND":
            return min(self.current_stake * 2, self.config.max_chaal)
        return min(self.current_stake * 4, self.config.max_chaal)

    def can_bet_blind(self, seat: Seat) -> bool:
        if seat.status != "BLIND":
            return False
        if self.config.max_blind_rounds > 0 and seat.blind_rounds_played >= self.config.max_blind_rounds:
            return False
        return True

    def see_cards(self, user_id: int) -> list[Card]:
        seat = self._require_seat(user_id)
        if seat.status == "PACKED":
            raise ValueError("Packed players cannot see cards")
        if seat.status == "BLIND":
            seat.status = "SEEN"
            self.last_action_text = f"{seat.display_name} saw their cards 👁️"
        return seat.cards

    def _require_turn_seat(self, user_id: int) -> Seat:
        if self.phase != "PLAYING":
            raise ValueError("Table is not accepting turn actions right now")
        cur = self.current_seat
        if cur is None or cur.user_id != user_id:
            raise ValueError("It is not your turn")
        return cur

    def _require_seat(self, user_id: int) -> Seat:
        seat = self.get_seat(user_id)
        if seat is None:
            raise ValueError("Player is not at this table")
        return seat

    def _apply_bet(self, seat: Seat, amount: int) -> int:
        paid = min(seat.chips, amount)
        seat.chips -= paid
        seat.total_bet += paid
        seat.current_round_bet = paid
        self.pot += paid
        if seat.chips == 0:
            seat.status = "ALL_IN"
        return paid

    def bet(self, user_id: int, is_raise: bool = False) -> dict[str, Any]:
        seat = self._require_turn_seat(user_id)
        was_blind = seat.status == "BLIND"
        if was_blind and not self.can_bet_blind(seat):
            raise ValueError("Max blind rounds reached; you must See Cards first")

        target_bet = self.raise_amount(seat) if is_raise else self.required_call_amount(seat)
        if is_raise and seat.chips < target_bet:
            raise ValueError("Insufficient chips to raise; use Call or All-In")

        paid = self._apply_bet(seat, target_bet)
        if is_raise:
            if was_blind:
                self.current_stake = min(self.current_stake * 2, self.config.max_chaal)
            else:
                self.current_stake = min(self.current_stake * 2, max(1, self.config.max_chaal // 2))

        if was_blind:
            seat.blind_rounds_played += 1

        if seat.status == "ALL_IN":
            self.last_action_text = f"{seat.display_name} went ALL-IN ({paid:,}) 🔥"
        elif is_raise:
            kind = "Blind Raise" if was_blind else "Raise"
            self.last_action_text = f"{seat.display_name} {kind} {paid:,} 💰"
        else:
            kind = "Blind" if was_blind else "Chaal"
            self.last_action_text = f"{seat.display_name} {kind} {paid:,}"

        return self._post_action_check(show_requester_id=None)

    def pack(self, user_id: int, timed_out: bool = False) -> dict[str, Any]:
        seat = self._require_turn_seat(user_id)
        seat.status = "PACKED"
        suffix = " (Timeout)" if timed_out else ""
        self.last_action_text = f"{seat.display_name} Packed{suffix} 🏳️"
        return self._post_action_check(show_requester_id=None)

    def previous_active_seat(self, from_user_id: int) -> Seat | None:
        idx = next((i for i, s in enumerate(self.seats) if s.user_id == from_user_id), None)
        if idx is None:
            return None
        n = len(self.seats)
        for offset in range(1, n):
            cand = self.seats[(idx - offset) % n]
            if cand.is_contender and cand.user_id != from_user_id:
                return cand
        return None

    def can_request_sideshow(self, user_id: int) -> tuple[bool, str]:
        if not self.config.sideshow_enabled:
            return False, "Sideshow is disabled on this table"
        if self.phase != "PLAYING":
            return False, "Cannot request sideshow right now"
        cur = self.current_seat
        if cur is None or cur.user_id != user_id:
            return False, "Not your turn"
        if len(self.contenders) <= 2:
            return False, "Use Show when only 2 players remain"
        if cur.status != "SEEN":
            return False, "You must see your cards before requesting a Sideshow"
        prev = self.previous_active_seat(user_id)
        if prev is None or prev.status != "SEEN":
            return False, "Previous active player must also be Seen for a Sideshow"
        cost = self.required_call_amount(cur)
        if cur.chips < cost:
            return False, f"Need {cost:,} chips for Sideshow"
        return True, ""

    def request_sideshow(self, user_id: int) -> SideshowRequest:
        ok, err = self.can_request_sideshow(user_id)
        if not ok:
            raise ValueError(err)
        cur = self._require_turn_seat(user_id)
        prev = self.previous_active_seat(user_id)
        assert prev is not None

        cost = self.required_call_amount(cur)
        self._apply_bet(cur, cost)
        self.pending_sideshow = SideshowRequest(requester_id=cur.user_id, target_id=prev.user_id)
        self.phase = "SIDESHOW"
        self.last_action_text = (
            f"{cur.display_name} paid {cost:,} & requested Sideshow with {prev.display_name} 🤝"
        )
        return self.pending_sideshow

    def respond_sideshow(self, responder_id: int, accept: bool) -> dict[str, Any]:
        if self.phase != "SIDESHOW" or self.pending_sideshow is None:
            raise ValueError("No pending sideshow request")
        req = self.pending_sideshow
        if responder_id != req.target_id:
            raise ValueError("Only the target player can respond to this sideshow")

        requester = self._require_seat(req.requester_id)
        target = self._require_seat(req.target_id)
        hukam_rank = self.hukam_card.rank if self.hukam_card else None

        eval_req = evaluate_hand(requester.cards, self.config.variation, hukam_rank)
        eval_tgt = evaluate_hand(target.cards, self.config.variation, hukam_rank)

        self.pending_sideshow = None
        self.phase = "PLAYING"

        loser_id: int | None = None
        if accept:
            if eval_req.compare_key() > eval_tgt.compare_key():
                target.status = "PACKED"
                loser_id = target.user_id
                self.last_action_text = (
                    f"Sideshow accepted! {requester.display_name} won; {target.display_name} packed."
                )
            else:
                # Target wins on higher hand OR tie (requester packs on tie)
                requester.status = "PACKED"
                loser_id = requester.user_id
                self.last_action_text = (
                    f"Sideshow accepted! {target.display_name} won; {requester.display_name} packed."
                )
        else:
            self.last_action_text = f"{target.display_name} declined the Sideshow."

        res = self._post_action_check(show_requester_id=None)
        res["sideshow_accepted"] = accept
        res["requester_id"] = requester.user_id
        res["target_id"] = target.user_id
        res["loser_id"] = loser_id
        res["eval_requester"] = eval_req
        res["eval_target"] = eval_tgt
        return res

    def can_show(self, user_id: int) -> tuple[bool, str]:
        if self.phase != "PLAYING":
            return False, "Cannot show right now"
        cur = self.current_seat
        if cur is None or cur.user_id != user_id:
            return False, "Not your turn"
        if len(self.contenders) != 2:
            return False, "Show is only allowed when 2 active players remain"
        if cur.status == "BLIND" and not self.config.allow_blind_show:
            return False, "Blind Show is disabled; See Cards first"
        return True, ""

    def request_show(self, user_id: int) -> dict[str, Any]:
        ok, err = self.can_show(user_id)
        if not ok:
            raise ValueError(err)
        cur = self._require_turn_seat(user_id)
        cost = self.required_call_amount(cur)
        self._apply_bet(cur, cost)
        self.last_action_text = f"{cur.display_name} called SHOW! 🃏"
        return self._resolve_showdown(reason="Show", show_requester_id=cur.user_id)

    def _post_action_check(self, show_requester_id: int | None) -> dict[str, Any]:
        contenders = self.contenders
        if len(contenders) == 1:
            return self._resolve_showdown(reason="All others packed", show_requester_id=None)

        # Auto-Show on Pot Limit
        if self.config.pot_limit > 0 and self.pot >= self.config.pot_limit:
            return self._resolve_showdown(reason="Pot Limit Reached (Auto-Show)", show_requester_id=None)

        # If no players can act, or only 1 player can act and has already covered all All-In bets
        actors = self.active_actors
        if len(actors) == 0:
            return self._resolve_showdown(reason="All players All-In", show_requester_id=None)
        if len(actors) == 1:
            only_actor = actors[0]
            max_contender_bet = max(c.total_bet for c in contenders)
            if only_actor.total_bet >= max_contender_bet:
                return self._resolve_showdown(reason="All-In Showdown", show_requester_id=None)

        self._advance_turn()
        return {"finished": False, "showdown": None}

    def _resolve_showdown(self, reason: str, show_requester_id: int | None) -> dict[str, Any]:
        self.phase = "SHOWDOWN"
        contenders = self.contenders
        hukam_rank = self.hukam_card.rank if self.hukam_card else None

        hand_evals: dict[int, EvaluatedHand] = {
            s.user_id: evaluate_hand(s.cards, self.config.variation, hukam_rank)
            for s in contenders
        }

        payouts: dict[int, int] = {s.user_id: 0 for s in self.seats}

        if len(contenders) == 1:
            winner = contenders[0]
            payouts[winner.user_id] = self.pot
            winner.chips += self.pot
            winners = [winner.user_id]
        else:
            # Side-pot safe distribution
            contributors = [s for s in self.seats if s.total_bet > 0]
            levels = sorted({s.total_bet for s in contributors})
            total_bet_pot = sum(s.total_bet for s in contributors)
            extra_seed = max(0, self.pot - total_bet_pot)

            prev_level = 0
            all_winners: set[int] = set()
            for idx, level in enumerate(levels):
                pot_slice = sum(
                    max(0, min(s.total_bet, level) - prev_level) for s in contributors
                )
                if idx == 0:
                    pot_slice += extra_seed
                prev_level = level
                if pot_slice <= 0:
                    continue

                eligible = [s for s in contenders if s.total_bet >= level]
                if not eligible:
                    eligible = contenders

                best_key = max(hand_evals[s.user_id].compare_key() for s in eligible)
                tied = [s for s in eligible if hand_evals[s.user_id].compare_key() == best_key]

                # On 2-player Show tie, non-requester wins
                if len(tied) == 2 and show_requester_id is not None:
                    non_req = [s for s in tied if s.user_id != show_requester_id]
                    if non_req:
                        tied = non_req

                share, rem = divmod(pot_slice, len(tied))
                for i, w in enumerate(tied):
                    award = share + (1 if i < rem else 0)
                    payouts[w.user_id] += award
                    w.chips += award
                    all_winners.add(w.user_id)

            winners = sorted(all_winners)

        result = ShowdownResult(
            winners=winners,
            payouts={uid: amt for uid, amt in payouts.items() if amt > 0},
            hand_evals=hand_evals,
            reason=reason,
            total_pot=self.pot,
        )
        self.showdown_result = result
        self.phase = "FINISHED"
        return {"finished": True, "showdown": result}
