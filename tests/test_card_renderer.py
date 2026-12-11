"""Unit tests for procedural Pillow 52-card sprites & all scene renderers."""

from game_engine.card_renderer import (
    _CARD_SPRITE_CACHE,
    get_card_sprite,
    render_leaderboard_card,
    render_player_card,
    render_player_hand_card,
    render_showdown_card,
    render_sideshow_card,
    render_table_state,
)
from game_engine.cards import Deck, parse_card
from game_engine.hand_evaluator import evaluate_hand
from game_engine.table_engine import TableConfig, TableState


def _is_jpeg(data: bytes) -> bool:
    return len(data) > 500 and data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"


def test_52_card_sprites_and_lru_cache():
    _CARD_SPRITE_CACHE.clear()
    deck = Deck(shuffle=False)
    for c in deck.cards:
        sp = get_card_sprite(c)
        assert sp.size == (160, 232)
    back = get_card_sprite(None)
    assert back.size == (160, 232)
    assert len(_CARD_SPRITE_CACHE) == 53

    # Cache hit
    sp_again = get_card_sprite(deck.cards[0])
    assert sp_again is not None


def test_all_scene_renders_produce_valid_jpegs():
    c1, c2, c3 = parse_card("AS"), parse_card("2S"), parse_card("3S")
    dm_bytes = render_player_hand_card([c1, c2, c3], variation="classic", pot=1200, chaal_cost=200, player_name="Alice")
    assert _is_jpeg(dm_bytes)

    table = TableState.create(chat_id=1, creator_id=1, config=TableConfig(boot_amount=100, variation="hukam"))
    table.join_seat(1, "alice", "Alice", 5000)
    table.join_seat(2, "bob", "Bob", 5000)
    table.start_round()

    tbl_bytes = render_table_state(table)
    assert _is_jpeg(tbl_bytes)

    ev1 = evaluate_hand(table.get_seat(1).cards, "hukam", table.hukam_card.rank)
    ev2 = evaluate_hand(table.get_seat(2).cards, "hukam", table.hukam_card.rank)
    ss_bytes = render_sideshow_card(
        "Alice",
        table.get_seat(1).cards,
        ev1,
        "Bob",
        table.get_seat(2).cards,
        ev2,
        winner_side="requester",
        variation="hukam",
        hukam_card=table.hukam_card,
    )
    assert _is_jpeg(ss_bytes)

    res = table.pack(1)
    sd_bytes = render_showdown_card(table, res["showdown"])
    assert _is_jpeg(sd_bytes)

    career_bytes = render_player_card("Alice", "alice", 12500, {"games_played": 10, "games_won": 6, "biggest_pot": 4000, "trails_hit": 1})
    assert _is_jpeg(career_bytes)

    lb_bytes = render_leaderboard_card([{"display_name": "Alice", "chips": 12500, "games_won": 6}])
    assert _is_jpeg(lb_bytes)
