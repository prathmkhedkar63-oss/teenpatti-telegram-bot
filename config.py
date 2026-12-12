"""Application configuration and default runtime settings."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()


def _parse_int_set(raw: str) -> set[int]:
    out: set[int] = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out


DEFAULT_SETTINGS: dict[str, Any] = {
    # Modes
    "bot_enabled": True,
    "maintenance_mode": False,
    "tables_enabled": True,
    "bot_ai_enabled": True,
    "sideshow_enabled": True,
    "allow_blind_show": False,
    "allow_custom_boot": True,
    "allow_seed_pot": True,
    "auto_delete_old_tables": True,
    "christmas_theme": True,
    "action_classic_deal": True,
    "daily_reminder_enabled": True,
    # Fun features (Christmas update)
    "spin_enabled": True,
    "spin_cooldown_hours": 24,
    "santa_gifts_enabled": True,
    "santa_gift_chance": 0.25,
    "santa_daily_cap": 3,
    "table_emotes_enabled": True,
    "last_daily_reminder_date": "",
    # Table Rules
    "default_boot": 100,
    "min_boot": 10,
    "max_boot": 50000,
    "max_chaal_multiplier": 32,
    "pot_limit_multiplier": 128,
    "max_blind_rounds": 4,
    "turn_timeout_seconds": 45,
    "lobby_countdown_seconds": 30,
    "daily_bonus_chips": 2500,
    "starter_chips": 10000,
    "rescue_chips": 1000,
    # Anti-Spam
    "antispam_enabled": True,
    "rate_limit_seconds": 1.2,
    "heavy_cmd_cooldown": 5.0,
    "flood_count": 6,
    # Media & RAM
    "media_images_enabled": True,
    "card_render_quality": 92,
    "ram_soft_watermark_mb": int(os.getenv("RAM_SOFT_WATERMARK_MB", "210")),
    "max_backup_copies": 5,
    "backup_interval_minutes": 60,
    # Cached Telegram file_ids
    "media_file_ids": {},
}


@dataclass(slots=True)
class AppConfig:
    bot_token: str = field(default_factory=lambda: os.getenv("BOT_TOKEN", "").strip())
    owner_ids: set[int] = field(default_factory=lambda: _parse_int_set(os.getenv("OWNER_IDS", "")))
    use_webhook: str = field(default_factory=lambda: os.getenv("USE_WEBHOOK", "auto").strip().lower())
    webhook_url: str = field(
        default_factory=lambda: (
            os.getenv("WEBHOOK_URL", "").strip()
            or os.getenv("RENDER_EXTERNAL_URL", "").strip()
        ).rstrip("/")
    )
    webhook_secret: str = field(
        default_factory=lambda: os.getenv("WEBHOOK_SECRET", "teenpatti-webhook-secret").strip()
    )
    webhook_path: str = "/telegram/webhook"
    port: int = field(default_factory=lambda: int(os.getenv("PORT", "8080")))
    api_enabled: bool = field(
        default_factory=lambda: os.getenv("API_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    )
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "").strip())
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "data")))
    ram_soft_watermark_mb: int = field(
        default_factory=lambda: int(os.getenv("RAM_SOFT_WATERMARK_MB", "210"))
    )

    @property
    def should_use_webhook(self) -> bool:
        if self.use_webhook in {"true", "1", "yes"}:
            return bool(self.webhook_url)
        if self.use_webhook in {"false", "0", "no"}:
            return False
        # auto mode
        return bool(self.webhook_url)


config = AppConfig()
