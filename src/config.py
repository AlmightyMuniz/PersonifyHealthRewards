"""Configuration and path management for PersonifyHealthRewards."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


@dataclass
class AppConfig:
    """Runtime configuration loaded from environment variables and config.yaml."""

    data_dir: Path
    profile_dir: Path
    screenshot_dir: Path
    state_file: Path
    config_path: Path
    discord_webhook_url: str
    schedule_window_start: str
    schedule_jitter_minutes: int
    personify_email: str = ""
    personify_password: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def portal(self) -> dict[str, Any]:
        return self.raw.get("portal", {})

    @property
    def timing(self) -> dict[str, Any]:
        return self.raw.get("timing", {})

    @property
    def activities(self) -> dict[str, Any]:
        return self.raw.get("activities", {})


def load_config() -> AppConfig:
    """Load environment variables and YAML configuration."""
    load_dotenv()

    default_data = Path("/data") if Path("/data").exists() else Path.cwd() / "data"
    data_dir = Path(os.environ.get("DATA_DIR", str(default_data))).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)

    profile_dir = data_dir / "browser_profile"
    screenshot_dir = data_dir / "screenshots"
    state_file = data_dir / "run_state.json"
    profile_dir.mkdir(parents=True, exist_ok=True)
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    default_cfg = data_dir / "config.yaml"
    if not default_cfg.exists():
        fallback = Path(__file__).resolve().parent.parent / "config.example.yaml"
        if fallback.exists():
            default_cfg.write_text(fallback.read_text(encoding="utf-8"), encoding="utf-8")

    config_path = Path(os.environ.get("CONFIG_PATH", str(default_cfg))).expanduser()
    raw: dict[str, Any] = {}
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}

    return AppConfig(
        data_dir=data_dir,
        profile_dir=profile_dir,
        screenshot_dir=screenshot_dir,
        state_file=state_file,
        config_path=config_path,
        discord_webhook_url=os.environ.get("DISCORD_WEBHOOK_URL", "").strip(),
        schedule_window_start=os.environ.get("SCHEDULE_WINDOW_START", "").strip(),
        schedule_jitter_minutes=int(os.environ.get("SCHEDULE_JITTER_MINUTES", "15") or 15),
        personify_email=os.environ.get("PERSONIFY_EMAIL", "").strip(),
        personify_password=os.environ.get("PERSONIFY_PASSWORD", ""),
        raw=raw,
    )
