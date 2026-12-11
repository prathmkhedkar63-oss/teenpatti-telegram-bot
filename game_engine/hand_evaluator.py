"""Authentic Teen Patti 3-card hand evaluator supporting Classic, Muflis, AK47, and Hukam."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Literal, Sequence

from game_engine.cards import Card, RANKS, RANK_LABELS, SUITS

Variation = Literal["classic", "muflis", "ak47", "hukam"]

AK47_WILD_RANKS = frozenset({14, 13, 4, 7})  # A, K, 4, 7


class HandCategory(IntEnum):
    HIGH_CARD = 1
    PAIR = 2
    COLOR = 3
    SEQUENCE = 4
    PURE_SEQUENCE = 5
    TRAIL = 6


HAND_CATEGORY_NAMES: dict[int, str] = {
    HandCategory.TRAIL: "Trail (Trio)",
    HandCategory.PURE_SEQUENCE: "Pure Sequence",
    HandCategory.SEQUENCE: "Sequence",
    HandCategory.COLOR: "Color (Flush)",
    HandCategory.PAIR: "Pair",
    HandCategory.HIGH_CARD: "High Card",
}


@dataclass(frozen=True, slots=True)
class EvaluatedHand:
    category: HandCategory
    tiebreak: tuple[int, ...]
    variation: Variation = "classic"
    label: str = ""

    @property
    def classic_score(self) -> tuple[int, tuple[int, ...]]:
        return (int(self.category), self.tiebreak)

    def compare_key(self) -> tuple[int, ...]:
        """Comparable key where LARGER tuple always means BETTER hand in the active variation."""
        flat = (int(self.category), *self.tiebreak)
        if self.variation == "muflis":
            # Invert every component so worst classic hand becomes highest key
            return tuple(-x for x in flat)
        return flat

    @property
    def category_name(self) -> str:
        return HAND_CATEGORY_NAMES[int(self.category)]


def _sequence_rank(ranks_sorted_desc: tuple[int, int, int]) -> int | None:
    """Return sequence strength if 3 distinct ranks form a valid Teen Patti sequence.

    A-2-3 is highest (15), then A-K-Q (14), K-Q-J (13), ..., 4-3-2 (4).
    2-A-K is NOT a valid sequence.
    """
    r1, r2, r3 = ranks_sorted_desc
    if r1 == 14 and r2 == 3 and r3 == 2:
        return 15  # A-2-3 beats A-K-Q
    if r1 - r2 == 1 and r2 - r3 == 1:
        return r1
    return None


def _format_cards_label(ranks_desc: Sequence[int]) -> str:
    return "-".join(RANK_LABELS[r] for r in ranks_desc)


def _evaluate_no_wild(cards: Sequence[Card]) -> tuple[HandCategory, tuple[int, ...], str]:
    if len(cards) != 3:
        raise ValueError("Teen Patti hand must contain exactly 3 cards")

    ranks = sorted((c.rank for c in cards), reverse=True)
    r_tuple = (ranks[0], ranks[1], ranks[2])
    is_flush = cards[0].suit == cards[1].suit == cards[2].suit

    # 1. Trail / Trio
    if r_tuple[0] == r_tuple[1] == r_tuple[2]:
        lbl = f"Trail • {_format_cards_label(r_tuple)}"
        return HandCategory.TRAIL, (r_tuple[0],), lbl

    # 2 & 3. Sequence / Pure Sequence
    seq_val = _sequence_rank(r_tuple)
    if seq_val is not None:
        display_ranks = (14, 2, 3) if seq_val == 15 else r_tuple
        if is_flush:
            return HandCategory.PURE_SEQUENCE, (seq_val,), f"Pure Sequence • {_format_cards_label(display_ranks)}"
        return HandCategory.SEQUENCE, (seq_val,), f"Sequence • {_format_cards_label(display_ranks)}"

    # 4. Color (Flush)
    if is_flush:
        return HandCategory.COLOR, r_tuple, f"Color • {_format_cards_label(r_tuple)}"

    # 5. Pair
    if r_tuple[0] == r_tuple[1]:
        pair_r, kicker = r_tuple[0], r_tuple[2]
        return HandCategory.PAIR, (pair_r, kicker), f"Pair of {RANK_LABELS[pair_r]}s • {RANK_LABELS[kicker]}"
    if r_tuple[1] == r_tuple[2]:
        pair_r, kicker = r_tuple[1], r_tuple[0]
        return HandCategory.PAIR, (pair_r, kicker), f"Pair of {RANK_LABELS[pair_r]}s • {RANK_LABELS[kicker]}"

    # 6. High Card
    return HandCategory.HIGH_CARD, r_tuple, f"High Card • {_format_cards_label(r_tuple)}"


def is_wild_card(card: Card, variation: Variation, hukam_rank: int | None = None) -> bool:
    if variation == "ak47":
        return card.rank in AK47_WILD_RANKS
    if variation == "hukam" and hukam_rank is not None:
        return card.rank == hukam_rank
    return False


def evaluate_hand(
    cards: Sequence[Card],
    variation: Variation = "classic",
    hukam_rank: int | None = None,
) -> EvaluatedHand:
    """Evaluate a 3-card Teen Patti hand under the given variation."""
    if len(cards) != 3:
        raise ValueError("Teen Patti hand must contain exactly 3 cards")

    if variation in ("classic", "muflis"):
        cat, tb, lbl = _evaluate_no_wild(cards)
        return EvaluatedHand(category=cat, tiebreak=tb, variation=variation, label=lbl)

    # Wildcard variations: ak47 or hukam
    naturals = [c for c in cards if not is_wild_card(c, variation, hukam_rank)]
    wild_count = 3 - len(naturals)

    if wild_count == 0:
        cat, tb, lbl = _evaluate_no_wild(cards)
        return EvaluatedHand(category=cat, tiebreak=tb, variation=variation, label=lbl)

    if wild_count == 3:
        return EvaluatedHand(
            category=HandCategory.TRAIL,
            tiebreak=(14,),
            variation=variation,
            label="Trail • A-A-A (Wild)",
        )

    if wild_count == 2:
        r = naturals[0].rank
        return EvaluatedHand(
            category=HandCategory.TRAIL,
            tiebreak=(r,),
            variation=variation,
            label=f"Trail • {RANK_LABELS[r]}-{RANK_LABELS[r]}-{RANK_LABELS[r]} (Wild)",
        )

    # wild_count == 1: iterate all 52 candidate cards excluding exact natural duplicates
    nat_set = {(c.rank, c.suit) for c in naturals}
    best_cat = HandCategory.HIGH_CARD
    best_tb: tuple[int, ...] = (0,)
    best_lbl = ""
    best_score: tuple[int, tuple[int, ...]] = (-1, ())

    for s in SUITS:
        for r in RANKS:
            if (r, s) in nat_set:
                continue
            cand = Card(rank=r, suit=s)
            cat, tb, lbl = _evaluate_no_wild([naturals[0], naturals[1], cand])
            score = (int(cat), tb)
            if score > best_score:
                best_score = score
                best_cat = cat
                best_tb = tb
                best_lbl = f"{lbl} (Wild)"

    return EvaluatedHand(category=best_cat, tiebreak=best_tb, variation=variation, label=best_lbl)


def compare_hands(
    cards_a: Sequence[Card],
    cards_b: Sequence[Card],
    variation: Variation = "classic",
    hukam_rank: int | None = None,
) -> int:
    """Return 1 if A > B, -1 if A < B, 0 if exact tie under variation."""
    eval_a = evaluate_hand(cards_a, variation=variation, hukam_rank=hukam_rank)
    eval_b = evaluate_hand(cards_b, variation=variation, hukam_rank=hukam_rank)
    key_a = eval_a.compare_key()
    key_b = eval_b.compare_key()
    if key_a > key_b:
        return 1
    if key_a < key_b:
        return -1
    return 0
