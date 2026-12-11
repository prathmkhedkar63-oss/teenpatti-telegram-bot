"""Card, Suit, Rank models and cryptographic Deck for Teen Patti."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

SUITS = ("S", "H", "D", "C")
SUIT_SYMBOLS = {"S": "♠", "H": "♥", "D": "♦", "C": "♣"}
SUIT_NAMES = {"S": "Spades", "H": "Hearts", "D": "Diamonds", "C": "Clubs"}

# Ranks 2..14 (11=J, 12=Q, 13=K, 14=A)
RANKS = tuple(range(2, 15))
RANK_LABELS = {
    2: "2",
    3: "3",
    4: "4",
    5: "5",
    6: "6",
    7: "7",
    8: "8",
    9: "9",
    10: "10",
    11: "J",
    12: "Q",
    13: "K",
    14: "A",
}
LABEL_TO_RANK = {v: k for k, v in RANK_LABELS.items()}

_RNG = secrets.SystemRandom()


@dataclass(frozen=True, slots=True)
class Card:
    rank: int  # 2..14
    suit: str  # S, H, D, C

    def __post_init__(self) -> None:
        if self.rank not in RANK_LABELS:
            raise ValueError(f"Invalid rank: {self.rank}")
        if self.suit not in SUITS:
            raise ValueError(f"Invalid suit: {self.suit}")

    @property
    def rank_label(self) -> str:
        return RANK_LABELS[self.rank]

    @property
    def suit_symbol(self) -> str:
        return SUIT_SYMBOLS[self.suit]

    @property
    def code(self) -> str:
        return f"{self.rank_label}{self.suit}"

    @property
    def display(self) -> str:
        return f"{self.rank_label}{self.suit_symbol}"

    def to_dict(self) -> dict[str, str | int]:
        return {"rank": self.rank, "suit": self.suit}

    @classmethod
    def from_dict(cls, data: dict[str, str | int]) -> Card:
        return cls(rank=int(data["rank"]), suit=str(data["suit"]))


def parse_card(code: str) -> Card:
    """Parse card code like 'AS', '10H', '2C', 'KD' or 'A♠'."""
    s = code.strip().upper()
    symbol_map = {"♠": "S", "♥": "H", "♦": "D", "♣": "C"}
    for sym, letter in symbol_map.items():
        if s.endswith(sym):
            s = s[:-1] + letter
            break
    suit = s[-1]
    rank_str = s[:-1]
    if rank_str not in LABEL_TO_RANK:
        raise ValueError(f"Invalid card code: {code}")
    return Card(rank=LABEL_TO_RANK[rank_str], suit=suit)


class Deck:
    """Standard 52-card deck shuffled with secrets.SystemRandom."""

    def __init__(self, shuffle: bool = True) -> None:
        self.cards: list[Card] = [Card(rank=r, suit=s) for s in SUITS for r in RANKS]
        if shuffle:
            self.shuffle()

    def shuffle(self) -> None:
        _RNG.shuffle(self.cards)

    def deal(self, count: int = 1) -> list[Card]:
        if count < 0 or count > len(self.cards):
            raise ValueError(f"Cannot deal {count} cards from {len(self.cards)} remaining")
        dealt = self.cards[:count]
        del self.cards[:count]
        return dealt

    def deal_one(self) -> Card:
        return self.deal(1)[0]
