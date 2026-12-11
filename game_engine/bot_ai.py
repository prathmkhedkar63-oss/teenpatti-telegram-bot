"""Smart Teen Patti Bot AI for /play_bot and optional seat fillers."""

from __future__ import annotations

import random

from game_engine.hand_evaluator import HandCategory, evaluate_hand
from game_engine.table_engine import Seat, TableState


class TeenPattiBotAI:
    """Evaluates hand strength, pot odds, blind/seen state, and decides actions."""

    def __init__(self, rng: random.Random | None = None, personality: str = "balanced") -> None:
        self._rng = rng or random.Random()
        self.personality = personality  # balanced | aggressive | tight | bluffer

    def hand_strength_score(self, table: TableState, seat: Seat) -> float:
        """Return normalized 0.0..1.0 hand strength in the table's variation."""
        hukam_rank = table.hukam_card.rank if table.hukam_card else None
        ev = evaluate_hand(seat.cards, table.config.variation, hukam_rank)

        base_map = {
            HandCategory.HIGH_CARD: 0.18,
            HandCategory.PAIR: 0.45,
            HandCategory.COLOR: 0.65,
            HandCategory.SEQUENCE: 0.78,
            HandCategory.PURE_SEQUENCE: 0.90,
            HandCategory.TRAIL: 0.98,
        }
        score = base_map[ev.category]
        if ev.tiebreak:
            score += (ev.tiebreak[0] / 14.0) * 0.08
        if table.config.variation == "muflis":
            score = 1.08 - score
        return max(0.05, min(0.99, score))

    def decide_action(self, table: TableState, seat: Seat) -> tuple[str, dict[str, bool]]:
        """Return (action_name, kwargs) where action_name in {'blind', 'chaal', 'raise', 'see', 'show', 'sideshow', 'pack'}."""
        contenders = table.contenders
        call_cost = table.required_call_amount(seat)

        # If blind and allowed, play blind 1-2 rounds probabilistically
        if seat.status == "BLIND":
            if table.can_bet_blind(seat) and seat.blind_rounds_played < 2 and self._rng.random() < 0.55:
                if seat.chips >= call_cost and call_cost <= seat.chips * 0.25:
                    return ("blind", {"is_raise": False})
            return ("see", {})

        # Seen evaluation
        strength = self.hand_strength_score(table, seat)
        pot_odds = call_cost / max(1, table.pot + call_cost)

        # 2-player Show opportunity
        if len(contenders) == 2:
            can_show, _ = table.can_show(seat.user_id)
            if can_show and (strength >= 0.72 or (strength >= 0.42 and self._rng.random() < 0.35)):
                return ("show", {})

        # Sideshow opportunity when >2 players
        if len(contenders) > 2:
            can_ss, _ = table.can_request_sideshow(seat.user_id)
            if can_ss and 0.42 <= strength <= 0.78 and self._rng.random() < 0.25:
                return ("sideshow", {})

        # Personality-tuned thresholds
        bluff_rate = {"aggressive": 0.16, "bluffer": 0.25, "tight": 0.04}.get(self.personality, 0.10)
        fold_floor = {"aggressive": 0.18, "bluffer": 0.20, "tight": 0.34}.get(self.personality, 0.24)
        raise_floor = {"aggressive": 0.62, "bluffer": 0.68, "tight": 0.82}.get(self.personality, 0.75)

        # Occasional bluff
        bluff = self._rng.random() < bluff_rate
        if strength < fold_floor and not bluff and call_cost > table.config.boot_amount * 2:
            return ("pack", {})
        if strength < pot_odds * 1.15 and not bluff and seat.chips > call_cost:
            return ("pack", {})

        # Raise on strong hands
        raise_cost = table.raise_amount(seat)
        if strength >= raise_floor and seat.chips >= raise_cost and self._rng.random() < 0.55:
            return ("chaal", {"is_raise": True})

        return ("chaal", {"is_raise": False})

    def decide_sideshow_response(self, table: TableState, seat: Seat) -> bool:
        """Accept sideshow if hand is decent or pot is small; decline if weak and want to bluff."""
        strength = self.hand_strength_score(table, seat)
        if strength >= 0.50:
            return True
        return self._rng.random() < 0.35
