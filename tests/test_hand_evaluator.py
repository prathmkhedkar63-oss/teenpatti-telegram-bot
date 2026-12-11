"""Unit tests for Teen Patti hand rankings & variations."""

from game_engine.cards import parse_card
from game_engine.hand_evaluator import HandCategory, compare_hands, evaluate_hand


def hand(*codes: str):
    return [parse_card(c) for c in codes]


def test_trail_beats_pure_sequence_and_a23_beats_akq():
    trail_2 = hand("2S", "2H", "2D")
    pure_a23 = hand("AS", "2S", "3S")
    pure_akq = hand("AH", "KH", "QH")
    seq_a23 = hand("AS", "2H", "3D")
    seq_akq = hand("AS", "KH", "QD")

    assert evaluate_hand(trail_2).category == HandCategory.TRAIL
    assert evaluate_hand(pure_a23).category == HandCategory.PURE_SEQUENCE
    assert compare_hands(trail_2, pure_a23) == 1
    assert compare_hands(pure_a23, pure_akq) == 1
    assert compare_hands(pure_akq, seq_a23) == 1
    assert compare_hands(seq_a23, seq_akq) == 1


def test_2ak_is_not_a_sequence():
    k2a_suited = hand("KS", "AS", "2S")
    k2a_offsuit = hand("KS", "AH", "2D")

    ev_s = evaluate_hand(k2a_suited)
    ev_o = evaluate_hand(k2a_offsuit)
    assert ev_s.category == HandCategory.COLOR
    assert ev_o.category == HandCategory.HIGH_CARD


def test_color_pair_high_card_tiebreakers():
    color_akj = hand("AS", "KS", "JS")
    color_ak10 = hand("AH", "KH", "10H")
    assert compare_hands(color_akj, color_ak10) == 1

    pair_kk_a = hand("KS", "KH", "AD")
    pair_kk_q = hand("KD", "KC", "QS")
    assert compare_hands(pair_kk_a, pair_kk_q) == 1

    hc_a92 = hand("AS", "9H", "2D")
    hc_a8k = hand("AC", "8D", "KS")
    assert compare_hands(hc_a8k, hc_a92) == 1


def test_muflis_inversion():
    worst_classic = hand("5S", "3H", "2D")
    best_classic = hand("AS", "AH", "AD")
    assert compare_hands(worst_classic, best_classic, variation="muflis") == 1


def test_ak47_wildcards():
    # Ace + King + 9 -> becomes Trail of 9s? No, Ace & King are wild + 9 -> Trail of 9s!
    # Wait: 4 + 7 + A -> 3 wildcards -> Trail of Aces!
    three_wilds = hand("AS", "4H", "7D")
    ev3 = evaluate_hand(three_wilds, variation="ak47")
    assert ev3.category == HandCategory.TRAIL
    assert ev3.tiebreak == (14,)

    # One wild (4C) + Q♠ + Q♥ -> Trail of Qs
    one_wild_pair = hand("4C", "QS", "QH")
    ev1 = evaluate_hand(one_wild_pair, variation="ak47")
    assert ev1.category == HandCategory.TRAIL
    assert ev1.tiebreak == (12,)


def test_hukam_wildcards():
    # Hukam = 6: 6H + JS + JD -> Trail of Jacks
    cards = hand("6H", "JS", "JD")
    ev = evaluate_hand(cards, variation="hukam", hukam_rank=6)
    assert ev.category == HandCategory.TRAIL
    assert ev.tiebreak == (11,)
