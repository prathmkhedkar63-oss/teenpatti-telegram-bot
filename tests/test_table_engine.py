"""Unit tests for Teen Patti TableState betting, Boot, Seed Pot, Side-pots, Sideshow & Show."""

import pytest

from game_engine.cards import parse_card
from game_engine.table_engine import TableConfig, TableState


def test_boot_seed_pot_and_insufficient_chips_rejection():
    cfg = TableConfig(boot_amount=200, seed_pot=500, variation="classic")
    table = TableState.create(chat_id=100, creator_id=1, config=cfg)

    with pytest.raises(ValueError, match="Insufficient chips"):
        table.join_seat(1, "u1", "Creator", 600)  # Needs 200 + 500 = 700

    table.join_seat(1, "u1", "Creator", 1000)
    with pytest.raises(ValueError, match="Insufficient chips"):
        table.join_seat(2, "u2", "LowChip", 150)

    table.join_seat(2, "u2", "Player2", 1000)
    assert table.projected_starting_pot() == 900

    table.start_round()
    assert table.pot == 900
    assert table.get_seat(1).chips == 300
    assert table.get_seat(2).chips == 800


def test_blind_1x_2x_vs_seen_2x_4x_betting():
    cfg = TableConfig(boot_amount=100, pot_limit_multiplier=0)
    table = TableState.create(chat_id=1, creator_id=1, config=cfg)
    table.join_seat(1, "u1", "P1", 5000)
    table.join_seat(2, "u2", "P2", 5000)
    table.start_round()

    # P1 blind call = 100
    assert table.required_call_amount(table.get_seat(1)) == 100
    table.bet(1, is_raise=False)
    assert table.pot == 300

    # P2 sees cards -> seen chaal = 200, raise = 400
    table.see_cards(2)
    assert table.required_call_amount(table.get_seat(2)) == 200
    assert table.raise_amount(table.get_seat(2)) == 400
    table.bet(2, is_raise=True)
    assert table.pot == 700
    assert table.current_stake == 200


def test_all_in_side_pot_split():
    cfg = TableConfig(boot_amount=100, pot_limit_multiplier=0)
    table = TableState.create(chat_id=1, creator_id=1, config=cfg)
    table.join_seat(1, "u1", "ShortStack", 200)   # 100 left after boot
    table.join_seat(2, "u2", "DeepA", 5000)
    table.join_seat(3, "u3", "DeepB", 5000)
    table.start_round()

    # Force deterministic hands: ShortStack has Trail of Aces, DeepA has Pair, DeepB has High Card
    table.get_seat(1).cards = [parse_card("AS"), parse_card("AH"), parse_card("AD")]
    table.get_seat(2).cards = [parse_card("KS"), parse_card("KH"), parse_card("2D")]
    table.get_seat(3).cards = [parse_card("QS"), parse_card("9H"), parse_card("4D")]

    # P1 blind call 100 -> goes ALL_IN (total_bet=200)
    table.bet(1)
    assert table.get_seat(1).status == "ALL_IN"

    # P2 raises blind to 200 (total_bet=300)
    table.bet(2, is_raise=True)
    # P3 sees and calls 400 (total_bet=500)
    table.see_cards(3)
    table.bet(3)
    # P2 sees and packs -> showdown between ShortStack (total_bet=200) and DeepB (total_bet=500)
    table.see_cards(2)
    res = table.pack(2)

    assert res["finished"] is True
    sd = res["showdown"]
    # Main pot (200 * 3 = 600) goes to ShortStack; side pot (300 from P3 + 100 extra from P2 = 400) goes to DeepB
    assert sd.payouts[1] == 600
    assert sd.payouts[3] == 400


def test_sideshow_accept_decline_and_tie():
    cfg = TableConfig(boot_amount=100, pot_limit_multiplier=0)
    table = TableState.create(chat_id=1, creator_id=1, config=cfg)
    for uid in (1, 2, 3):
        table.join_seat(uid, f"u{uid}", f"P{uid}", 5000)
    table.start_round()

    table.see_cards(1)
    table.see_cards(2)
    table.see_cards(3)

    # Identical rank hands for P1 and P2 -> tie on sideshow -> requester (P2) packs
    table.get_seat(1).cards = [parse_card("AS"), parse_card("KH"), parse_card("9D")]
    table.get_seat(2).cards = [parse_card("AC"), parse_card("KD"), parse_card("9S")]
    table.get_seat(3).cards = [parse_card("2S"), parse_card("3H"), parse_card("7D")]

    table.bet(1)  # P1 chaal 200
    table.request_sideshow(2)  # P2 requests sideshow with P1
    res = table.respond_sideshow(1, accept=True)
    assert res["sideshow_accepted"] is True
    assert res["loser_id"] == 2
    assert table.get_seat(2).status == "PACKED"


def test_pot_limit_auto_show():
    cfg = TableConfig(boot_amount=100, pot_limit_multiplier=4)  # pot_limit = 400
    table = TableState.create(chat_id=1, creator_id=1, config=cfg)
    table.join_seat(1, "u1", "P1", 5000)
    table.join_seat(2, "u2", "P2", 5000)
    table.start_round()  # pot = 200

    res = table.bet(1, is_raise=True)  # +200 -> pot = 400 >= pot_limit
    assert res["finished"] is True
    assert "Pot Limit" in res["showdown"].reason


def test_action_classic_deal_fair_multi_strong_hands():
    from game_engine.hand_evaluator import HandCategory, evaluate_hand

    cfg = TableConfig(boot_amount=100, variation="classic", action_classic_deal=True)
    table = TableState.create(chat_id=1, creator_id=1, config=cfg)
    for uid in (1, 2, 3, 4):
        table.join_seat(uid, f"u{uid}", f"P{uid}", 5000)

    table.start_round()
    all_cards = [c for s in table.seats for c in s.cards]
    assert len(all_cards) == 12
    assert len({c.code for c in all_cards}) == 12  # Strictly distinct 52-card deal

    cats = [evaluate_hand(s.cards, "classic").category for s in table.seats]
    assert sum(1 for c in cats if c >= HandCategory.PAIR) >= 2
    assert sum(1 for c in cats if c >= HandCategory.COLOR) >= 1
