"""Hybrid atomic JSON + optional PostgreSQL (asyncpg) database manager.

Designed for low-RAM (<512 MB) deployments:
- Uses orjson for fast, compact JSON serialization.
- Uses Blake2b write-dedup hashing so unchanged collections are never rewritten.
- Tracks per-collection versions (`table_version`) for fast middleware/cache invalidation.
- Supports cold-table eviction from RAM (`evict_cold_tables`) and automatic
  finished-table cleanup (`clear_finished_tables`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import shutil
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

import orjson

from config import DEFAULT_SETTINGS, config

COLLECTIONS = (
    "users",
    "wallets",
    "statistics",
    "active_tables",
    "tournaments",
    "admins",
    "audit_logs",
    "settings",
    "leaderboard",
    "known_groups",
)


class HybridDatabase:
    """Thread/async-safe atomic JSON database with optional asyncpg mirror."""

    def __init__(self, data_dir: Path | str | None = None, database_url: str | None = None) -> None:
        self.data_dir = Path(data_dir or config.data_dir)
        self.backup_dir = self.data_dir / "backups"
        self.database_url = (database_url if database_url is not None else config.database_url).strip()

        self._cache: dict[str, dict[str, Any]] = {}
        self._hashes: dict[str, bytes] = {}
        self._versions: dict[str, int] = {name: 1 for name in COLLECTIONS}
        self._last_access: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {name: asyncio.Lock() for name in COLLECTIONS}
        self._pg_pool: Any = None
        self._initialized = False
        self._pending: dict[str, bytes] = {}
        self._flusher: asyncio.Task[None] | None = None

    def _file_path(self, collection: str) -> Path:
        return self.data_dir / f"{collection}.json"

    def _default_payload(self, collection: str) -> dict[str, Any]:
        if collection == "settings":
            return deepcopy(DEFAULT_SETTINGS)
        if collection == "admins":
            return {"admin_ids": sorted(config.owner_ids), "banned_ids": []}
        if collection == "audit_logs":
            return {"entries": []}
        if collection == "leaderboard":
            return {"top_players": [], "updated_at": 0}
        return {}

    async def init(self) -> None:
        if self._initialized:
            return
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)

        if self.database_url:
            try:
                import asyncpg  # type: ignore

                self._pg_pool = await asyncpg.create_pool(self.database_url, min_size=1, max_size=4)
                async with self._pg_pool.acquire() as conn:
                    await conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS kv_collections (
                            name TEXT PRIMARY KEY,
                            payload JSONB NOT NULL,
                            updated_at DOUBLE PRECISION NOT NULL
                        )
                        """
                    )
            except Exception:
                self._pg_pool = None

        # Ensure settings & admins exist on startup
        for col in ("settings", "admins"):
            data = await self.load(col)
            if col == "settings":
                changed = False
                for k, v in DEFAULT_SETTINGS.items():
                    if k not in data:
                        data[k] = deepcopy(v)
                        changed = True
                if changed:
                    await self.save(col, data)
            elif col == "admins":
                owners = set(data.get("admin_ids", [])) | config.owner_ids
                if set(data.get("admin_ids", [])) != owners:
                    data["admin_ids"] = sorted(owners)
                    await self.save(col, data)

        self._initialized = True

    async def _flush_loop(self) -> None:
        try:
            while self._pending:
                await asyncio.sleep(0.4)
                await self.flush()
        except asyncio.CancelledError:
            pass
        finally:
            self._flusher = None

    async def flush(self) -> None:
        """Write pending collections to disk/PG off the event loop."""
        if not self._pending:
            return
        batch, self._pending = self._pending, {}

        def _write_all() -> None:
            for name, raw in batch.items():
                self._write_atomic(self._file_path(name), raw)

        try:
            await asyncio.to_thread(_write_all)
        except Exception:
            for name, raw in batch.items():
                self._pending.setdefault(name, raw)
            raise
        if self._pg_pool is not None:
            for name, raw in batch.items():
                try:
                    async with self._pg_pool.acquire() as conn:
                        await conn.execute(
                            """
                            INSERT INTO kv_collections (name, payload, updated_at)
                            VALUES ($1, $2::jsonb, $3)
                            ON CONFLICT (name) DO UPDATE
                            SET payload = EXCLUDED.payload, updated_at = EXCLUDED.updated_at
                            """,
                            name,
                            raw.decode("utf-8"),
                            time.time(),
                        )
                except Exception:
                    pass

    async def close(self) -> None:
        if self._flusher is not None:
            self._flusher.cancel()
        with contextlib.suppress(Exception):
            await self.flush()
        if self._pg_pool is not None:
            await self._pg_pool.close()
            self._pg_pool = None

    def table_version(self, collection: str) -> int:
        return self._versions.get(collection, 1)

    def _bump_version(self, collection: str) -> None:
        self._versions[collection] = self._versions.get(collection, 1) + 1

    def _digest(self, raw: bytes) -> bytes:
        return hashlib.blake2b(raw, digest_size=16).digest()

    async def load(self, collection: str) -> dict[str, Any]:
        self._last_access[collection] = time.monotonic()
        if collection in self._cache:
            return self._cache[collection]

        lock = self._locks.setdefault(collection, asyncio.Lock())
        async with lock:
            if collection in self._cache:
                return self._cache[collection]

            data: dict[str, Any] | None = None
            raw_bytes: bytes | None = None

            if self._pg_pool is not None:
                try:
                    async with self._pg_pool.acquire() as conn:
                        row = await conn.fetchrow(
                            "SELECT payload FROM kv_collections WHERE name = $1", collection
                        )
                        if row and row["payload"] is not None:
                            payload = row["payload"]
                            if isinstance(payload, str):
                                raw_bytes = payload.encode("utf-8")
                                data = orjson.loads(raw_bytes)
                            else:
                                data = dict(payload)
                                raw_bytes = orjson.dumps(data)
                except Exception:
                    data = None

            path = self._file_path(collection)
            if data is None and path.exists():
                raw_bytes = path.read_bytes()
                if raw_bytes:
                    data = orjson.loads(raw_bytes)

            if data is None:
                data = self._default_payload(collection)
                raw_bytes = orjson.dumps(data)
                self._write_atomic(path, raw_bytes)

            self._cache[collection] = data
            self._hashes[collection] = self._digest(raw_bytes or orjson.dumps(data))
            self._last_access[collection] = time.monotonic()
            return data

    def _write_atomic(self, path: Path, raw: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    async def save(self, collection: str, data: dict[str, Any] | None = None) -> bool:
        """Persist collection if Blake2b hash changed. Returns True if written."""
        lock = self._locks.setdefault(collection, asyncio.Lock())
        async with lock:
            if data is not None:
                self._cache[collection] = data
            elif collection not in self._cache:
                return False

            payload = self._cache[collection]
            raw = orjson.dumps(payload, option=orjson.OPT_NON_STR_KEYS)
            digest = self._digest(raw)
            if self._hashes.get(collection) == digest:
                self._last_access[collection] = time.monotonic()
                return False

            # Write-behind: disk/fsync happens in a worker thread, never blocking gameplay.
            self._pending[collection] = raw
            if self._flusher is None or self._flusher.done():
                try:
                    self._flusher = asyncio.get_running_loop().create_task(self._flush_loop())
                except RuntimeError:
                    pass

            self._hashes[collection] = digest
            self._last_access[collection] = time.monotonic()
            self._bump_version(collection)
            return True

    async def get_settings(self) -> dict[str, Any]:
        return await self.load("settings")

    async def update_setting(self, key: str, value: Any) -> dict[str, Any]:
        settings = await self.load("settings")
        settings[key] = value
        await self.save("settings", settings)
        return settings

    async def append_audit(self, actor_id: int, action: str, details: str = "") -> None:
        logs = await self.load("audit_logs")
        entries: list[dict[str, Any]] = logs.setdefault("entries", [])
        entries.append(
            {
                "ts": int(time.time()),
                "actor_id": actor_id,
                "action": action,
                "details": details[:240],
            }
        )
        if len(entries) > 500:
            logs["entries"] = entries[-500:]
        await self.save("audit_logs", logs)

    async def clear_finished_tables(self) -> int:
        tables = await self.load("active_tables")
        to_remove = [
            tid
            for tid, t in tables.items()
            if isinstance(t, dict) and t.get("status") in {"finished", "cancelled"}
        ]
        if not to_remove:
            return 0
        for tid in to_remove:
            tables.pop(tid, None)
        await self.save("active_tables", tables)
        return len(to_remove)

    def evict_cold_tables(self, max_idle_seconds: float = 180.0) -> int:
        """Evict non-critical cold collections from RAM cache."""
        now = time.monotonic()
        pinned = {"settings", "admins", "active_tables"}
        evicted = 0
        for name in list(self._cache.keys()):
            if name in pinned:
                continue
            last = self._last_access.get(name, 0.0)
            if now - last >= max_idle_seconds:
                self._cache.pop(name, None)
                evicted += 1
        return evicted

    async def create_backup(self, max_copies: int = 5) -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        dest = self.backup_dir / f"backup_{stamp}"
        dest.mkdir(parents=True, exist_ok=True)
        for name in COLLECTIONS:
            src = self._file_path(name)
            if src.exists():
                shutil.copy2(src, dest / f"{name}.json")

        # Prune old backups
        backups = sorted(
            [p for p in self.backup_dir.iterdir() if p.is_dir() and p.name.startswith("backup_")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in backups[max_copies:]:
            shutil.rmtree(old, ignore_errors=True)
        return dest

    async def export_all_json(self) -> bytes:
        bundle: dict[str, Any] = {}
        for name in COLLECTIONS:
            bundle[name] = await self.load(name)
        return orjson.dumps(bundle, option=orjson.OPT_INDENT_2 | orjson.OPT_NON_STR_KEYS)


db = HybridDatabase()
