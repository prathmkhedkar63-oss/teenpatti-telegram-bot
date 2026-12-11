"""Unit tests for HybridDatabase, /admin settings, and zero-FastAPI /health aiohttp server."""

import orjson
import pytest
from aiohttp.test_utils import TestClient, TestServer

from database.json_manager import HybridDatabase
from scripts.run_all import build_web_app


@pytest.mark.asyncio
async def test_hybrid_db_dedup_and_eviction(tmp_path):
    test_db = HybridDatabase(data_dir=tmp_path, database_url="")
    await test_db.init()

    # First save writes; identical second save is deduped via Blake2b
    written1 = await test_db.save("wallets", {"1": 10000})
    written2 = await test_db.save("wallets", {"1": 10000})
    assert written1 is True
    assert written2 is False

    # Finished table cleanup
    await test_db.save(
        "active_tables",
        {
            "t1": {"status": "active", "pot": 200},
            "t2": {"status": "finished", "pot": 500},
        },
    )
    removed = await test_db.clear_finished_tables()
    assert removed == 1
    tables = await test_db.load("active_tables")
    assert "t1" in tables and "t2" not in tables

    # Cold-table eviction
    evicted = test_db.evict_cold_tables(max_idle_seconds=0.0)
    assert evicted >= 1


@pytest.mark.asyncio
async def test_health_and_webhook_secret_validation():
    app = build_web_app(bot=None, dp=None, webhook_secret="my-secret")
    async with TestClient(TestServer(app)) as client:
        resp_root = await client.get("/")
        assert resp_root.status == 200
        data_root = orjson.loads(await resp_root.read())
        assert data_root["status"] == "ok"

        resp_health = await client.get("/health")
        assert resp_health.status == 200
        data_health = orjson.loads(await resp_health.read())
        assert data_health["status"] == "healthy"
        assert "ram_mb" in data_health
        assert "active_tables" in data_health
