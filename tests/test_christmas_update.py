"""Tests for the Christmas update: badges, /spin, Santa gifts, rivalry, emotes, hints, pot setup."""

import pytest
import pytest_asyncio

import bot.services.economy_service as eco_mod
from bot.handlers.game import _config_keyboard, _config_text
from bot.services.economy_service import BADGES, EconomyService
from bot.services.table_service import EMOTES, TableService, hand_strength_hint
from database.json_manager import HybridDatabase
from game_engine.card_renderer import render_rivalry_card, render_santa_card
from game_engine.cards import parse_card
from game_engine.hand_evaluator import evaluate_hand
from game_engine.table_engine import TableConfig, TableState


def _is_jpeg(data: bytes) -> bool:
    return len(data) > 500 and data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"


@pytest_asyncio.fixture
async def eco(tmp_path, monkeypatch):
    test_db = HybridDatabase(data_dir=tmp_path, database_url="")
    await test_db.init()
    monkeypatch.setattr(eco_mod, "db", test_db)
    return EconomyService()


@pytest.mark.asyncio
async def test_spin_once_per_day(eco):
    await eco.ensure_user(1, "a", "Alice")
    start = await eco.get_chips(1)
    ok, prize, bal, _ = await eco.claim_spin(1)
    assert ok and prize > 0 and bal == start + prize
    ok2, prize2, bal2, msg2 = await eco.claim_spin(1)
    assert not ok2 and prize2 == 0 and bal2 == bal and "Next free spin" in msg2


@pytest.mark.asyncio
async def test_santa_gift_daily_cap(eco):
    await eco.ensure_user(2, "b", "Bob")
    got = [await eco.grant_santa_gift(2) for _ in range(5)]
    assert all(x > 0 for x in got[:3])
    assert got[3:] == [0, 0]  # default cap = 3 per day
    stats = (await eco_mod.db.load("statistics"))["2"]
    assert "Santa's Favourite" in stats["achievements"]


@pytest.mark.asyncio
async def test_badges_unlock_and_return_new(eco):
    new = await eco.record_round_result(3, won=True, pot=60000, net_delta=500, hit_trail=True,
                                        variation="muflis", won_blind=True, start_chips=200)
    for b in ("First Win", "First Trail", "50k Pot Winner", "Muflis Master", "Blind Legend", "Comeback King"):
        assert b in new
    again = await eco.record_round_result(3, won=True, pot=100, net_delta=10, variation="muflis")
    assert "First Win" not in again
    assert all(b in BADGES for b in new)
    assert await eco.add_badge(3, "Lucky Jackpot") is True
    assert await eco.add_badge(3, "Lucky Jackpot") is False


@pytest.mark.asyncio
async def test_rivalry_records(eco):
    await eco.record_rivalry([10, 20, 30], {10})
    await eco.record_rivalry([10, 20], {20})
    await eco.record_rivalry([10, 20], {10, 20})  # split pot = draw
    r = await eco.get_rivalry(10, 20)
    assert r == {"games": 3, "a_wins": 1, "b_wins": 1, "draws": 1}
    flipped = await eco.get_rivalry(20, 10)
    assert flipped["a_wins"] == r["b_wins"] and flipped["b_wins"] == r["a_wins"]
    assert (await eco.get_rivalry(10, 99))["games"] == 0


def test_new_renderers_make_jpegs():
    assert _is_jpeg(render_rivalry_card("Alice", "Bob", 5, 2, 9))
    assert _is_jpeg(render_rivalry_card("Alice", "Bob", 0, 0, 0, christmas_theme=False))
    assert _is_jpeg(render_santa_card("Alice 🎅", 2500))


def test_hand_hint_labels():
    def hint(codes, var="classic"):
        ev = evaluate_hand([parse_card(c) for c in codes], var)
        return hand_strength_hint(ev, var)[0]

    assert "Monster" in hint(["AS", "AH", "AD"])
    assert "Monster" in hint(["AS", "2S", "3S"])
    assert "Weak" in hint(["9S", "5H", "2D"])
    assert "Monster" in hint(["5S", "3H", "2D"], "muflis")
    assert "Weak" in hint(["AS", "AH", "AD"], "muflis")


class _FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(text)

        class _M:
            message_id = 1

        return _M()

    async def delete_message(self, *a, **k):
        return True


@pytest.mark.asyncio
async def test_emote_rules(monkeypatch, tmp_path):
    import bot.services.table_service as ts_mod

    test_db = HybridDatabase(data_dir=tmp_path, database_url="")
    await test_db.init()
    monkeypatch.setattr(ts_mod, "db", test_db)
    svc = TableService()
    table = TableState.create(chat_id=1, creator_id=5, config=TableConfig())
    table.join_seat(5, "u", "Sam", 5000)
    bot = _FakeBot()
    assert await svc.send_emote(bot, table, 5, "cool", "Sam") is None
    assert "Sam" in bot.sent[0] and EMOTES["cool"][0] in bot.sent[0]
    assert "Slow down" in (await svc.send_emote(bot, table, 5, "cool", "Sam"))  # cooldown
    assert "seated" in (await svc.send_emote(bot, table, 99, "cool", "Eve"))
    assert (await svc.send_emote(bot, table, 5, "nope", "Sam")) == "Unknown emote."


def test_keyboards_have_emote_row_and_lobby_pot_info():
    svc = TableService()
    table = TableState.create(chat_id=1, creator_id=1, config=TableConfig(boot_amount=100, seed_pot=500))
    table.join_seat(1, "a", "A", 5000)
    table.join_seat(2, "b", "B", 5000)
    table.start_round()
    kb = svc.gameplay_keyboard(table)
    assert kb is not None and any(b.callback_data.startswith("tp:emo:") for b in kb.inline_keyboard[-1])
    svc.xmas = True
    assert "CHRISTMAS" in svc.lobby_text(table) and "Seed 500" in svc.lobby_text(table)
    svc.xmas = False
    assert "CHRISTMAS" not in svc.lobby_text(table)


def test_setup_screen_shows_pot_limit_and_seed():
    cfg = TableConfig(boot_amount=100, seed_pot=500, pot_limit_multiplier=64)
    txt = _config_text(cfg)
    assert "Seed Pot" in txt and "Pot Limit" in txt and "6,400" in txt and "Starting Pot" in txt
    data = [b.callback_data for row in _config_keyboard(cfg, True, True).inline_keyboard for b in row]
    assert "cfg:seed:1000" in data and "cfg:custom:plimit" in data and "cfg:pl:0" in data
    data_no_seed = [b.callback_data for row in _config_keyboard(cfg, True, False).inline_keyboard for b in row]
    assert not any(d.startswith("cfg:seed:") for d in data_no_seed)


@pytest.mark.asyncio
async def test_full_showdown_with_santa_badges_and_rivalry(monkeypatch, tmp_path):
    import bot.services.economy_service as e_mod
    import bot.services.media_service as m_mod
    import bot.services.table_service as ts_mod

    test_db = HybridDatabase(data_dir=tmp_path, database_url="")
    await test_db.init()
    for mod in (e_mod, ts_mod, m_mod):
        monkeypatch.setattr(mod, "db", test_db)

    sent: list[tuple[str, str]] = []

    async def fake_scene(self, bot, chat_id, image_bytes, caption, reply_markup=None, filename="x.jpg"):
        sent.append((filename, caption))

        class _M:
            message_id = len(sent)

        return _M()

    async def no_avatar(self, bot, uid):
        return None

    monkeypatch.setattr(m_mod.MediaService, "send_scene", fake_scene)
    monkeypatch.setattr(m_mod.MediaService, "get_avatar_bytes", no_avatar)
    monkeypatch.setattr(ts_mod.random, "random", lambda: 0.0)  # force the Santa drop

    eco = e_mod.economy_service
    await eco.ensure_user(1, "a", "Alice")
    await eco.ensure_user(2, "b", "Bob")
    svc = TableService()
    svc.xmas = True
    table = TableState.create(chat_id=7, creator_id=1, config=TableConfig(boot_amount=100))
    table.join_seat(1, "a", "Alice", 10000)
    table.join_seat(2, "b", "Bob", 10000)
    svc.tables[table.table_id] = table
    svc.chat_to_table[7] = table.table_id
    table.start_round()
    res = table.pack(table.current_seat.user_id)
    bot = _FakeBot()
    await svc.handle_post_action(bot, table, res)

    names = [f for f, _ in sent]
    assert "showdown.jpg" in names and "santa.jpg" in names
    assert any("Ho Ho Ho" in c for f, c in sent if f == "santa.jpg")
    assert any("unlocked" in t for t in bot.sent)  # badge announcement
    winner_id = res["showdown"].winners[0]
    rival = await eco.get_rivalry(1, 2)
    assert rival["games"] == 1 and (rival["a_wins"] + rival["b_wins"]) == 1
    assert table.table_id not in svc.tables
    assert winner_id in (1, 2)


@pytest.mark.asyncio
async def test_after_game_only_result_stays(monkeypatch, tmp_path):
    import asyncio
    from collections import deque

    import bot.services.economy_service as e_mod
    import bot.services.media_service as m_mod
    import bot.services.table_service as ts_mod

    test_db = HybridDatabase(data_dir=tmp_path, database_url="")
    await test_db.init()
    for mod in (e_mod, ts_mod, m_mod):
        monkeypatch.setattr(mod, "db", test_db)

    async def fake_scene(self, bot, chat_id, image_bytes, caption, reply_markup=None, filename="x.jpg"):
        class _M:
            message_id = 999  # the final result message

        return _M()

    async def no_avatar(self, bot, uid):
        return None

    monkeypatch.setattr(m_mod.MediaService, "send_scene", fake_scene)
    monkeypatch.setattr(m_mod.MediaService, "get_avatar_bytes", no_avatar)
    monkeypatch.setattr(ts_mod.random, "random", lambda: 0.99)  # no Santa

    deleted: list[int] = []

    class _Bot(_FakeBot):
        async def delete_message(self, chat_id, message_id):
            deleted.append(message_id)
            return True

    eco = e_mod.economy_service
    await eco.ensure_user(1, "a", "Alice")
    await eco.ensure_user(2, "b", "Bob")
    svc = TableService()
    table = TableState.create(chat_id=7, creator_id=1, config=TableConfig(boot_amount=100))
    table.join_seat(1, "a", "Alice", 10000)
    table.join_seat(2, "b", "Bob", 10000)
    table.message_id = 10  # lobby message
    svc.tables[table.table_id] = table
    svc.chat_to_table[7] = table.table_id
    svc._table_msgs[table.table_id] = deque([11, 12, 13])  # table pictures
    svc._aux_msgs[table.table_id] = [14]  # "15s left" warning
    table.start_round()
    res = table.pack(table.current_seat.user_id)
    await svc.handle_post_action(_Bot(), table, res)
    await asyncio.sleep(1.8)
    assert set(deleted) == {10, 11, 12, 13, 14}
    assert 999 not in deleted  # final result stays
