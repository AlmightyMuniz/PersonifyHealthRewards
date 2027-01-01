"""Configuration and path management for PersonifyHealthRewards."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

_ADDITIVE_LIST_KEYS = frozenset(
    {
        "login_url_indicators",
        "complete_button_selectors",
        "completed_selectors",
        "start_journey_selectors",
    }
)


def _merge_unique_list(override_list: list[Any], default_list: list[Any]) -> list[Any]:
    """Preserve override items in order, appending any new default items not yet present."""
    merged: list[Any] = []
    for item in list(override_list) + list(default_list):
        if item not in merged:
            merged.append(copy.deepcopy(item))
    return merged


def _merge_tracker_rules(
    default_rules: list[Any],
    override_rules: list[Any],
) -> list[Any]:
    """Merge tracker rules by case-insensitive `match` while keeping defaults order."""
    override_by_match: dict[str, dict[str, Any]] = {}
    extra_rules: list[Any] = []
    default_keys: set[str] = set()

    for rule in default_rules:
        if isinstance(rule, dict) and rule.get("match"):
            default_keys.add(str(rule["match"]).strip().lower())

    for rule in override_rules:
        if isinstance(rule, dict) and rule.get("match"):
            key = str(rule["match"]).strip().lower()
            if key in default_keys:
                override_by_match[key] = rule
            else:
                extra_rules.append(copy.deepcopy(rule))
        else:
            extra_rules.append(copy.deepcopy(rule))

    merged: list[Any] = []
    for rule in default_rules:
        if isinstance(rule, dict) and rule.get("match"):
            key = str(rule["match"]).strip().lower()
            if key in override_by_match:
                merged.append(_deep_merge_dict(rule, override_by_match[key]))
            else:
                merged.append(copy.deepcopy(rule))
        else:
            merged.append(copy.deepcopy(rule))

    merged.extend(extra_rules)
    return merged


def _deep_merge_dict(
    defaults: dict[str, Any],
    override: dict[str, Any],
    path: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Recursively merge override onto defaults with targeted list strategies."""
    merged = copy.deepcopy(defaults)
    for key, val in override.items():
        cur_path = path + (key,)
        if key not in merged:
            merged[key] = copy.deepcopy(val)
            continue

        base = merged[key]
        if isinstance(base, dict) and isinstance(val, dict):
            merged[key] = _deep_merge_dict(base, val, path=cur_path)
        elif isinstance(base, list) and isinstance(val, list):
            if cur_path == ("activities", "trackers", "rules"):
                merged[key] = _merge_tracker_rules(base, val)
            elif key in _ADDITIVE_LIST_KEYS:
                merged[key] = _merge_unique_list(val, base)
            elif key == "active_journey_selectors" and val == ["a.journey-tile"]:
                # Upgrade legacy unscoped selector automatically on redeploy
                merged[key] = copy.deepcopy(base)
            else:
                merged[key] = copy.deepcopy(val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def merge_config(defaults: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge user config.yaml overrides on top of bundled config.example.yaml defaults."""
    if not defaults:
        return copy.deepcopy(override)
    if not override:
        return copy.deepcopy(defaults)
    return _deep_merge_dict(defaults, override)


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
    manual_assist_enabled: bool = True
    manual_assist_timeout_minutes: int = 15
    novnc_public_url: str = "http://192.168.1.2:6080"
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
    """Load environment variables and merge YAML configuration with repo defaults."""
    load_dotenv()

    default_data = Path("/data") if Path("/data").exists() else Path.cwd() / "data"
    data_dir = Path(os.environ.get("DATA_DIR", str(default_data))).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)

    profile_dir = data_dir / "browser_profile"
    screenshot_dir = data_dir / "screenshots"
    state_file = data_dir / "run_state.json"
    profile_dir.mkdir(parents=True, exist_ok=True)
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    defaults_path = Path(__file__).resolve().parent.parent / "config.example.yaml"
    defaults: dict[str, Any] = {}
    if defaults_path.exists():
        with defaults_path.open("r", encoding="utf-8") as fh:
            defaults = yaml.safe_load(fh) or {}

    default_cfg = data_dir / "config.yaml"
    if not default_cfg.exists() and defaults_path.exists():
        default_cfg.write_text(defaults_path.read_text(encoding="utf-8"), encoding="utf-8")

    config_path = Path(os.environ.get("CONFIG_PATH", str(default_cfg))).expanduser()
    override: dict[str, Any] = {}
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as fh:
            override = yaml.safe_load(fh) or {}

    raw = merge_config(defaults, override)

    manual_assist_raw = os.environ.get("MANUAL_ASSIST_ENABLED", "true").strip().lower()
    manual_assist_enabled = manual_assist_raw not in {"0", "false", "no", "off"}
    manual_assist_timeout_minutes = int(os.environ.get("MANUAL_ASSIST_TIMEOUT_MINUTES", "15") or 15)
    novnc_port = os.environ.get("NOVNC_PORT", "6080").strip() or "6080"
    novnc_public_url = os.environ.get("NOVNC_PUBLIC_URL", f"http://192.168.1.2:{novnc_port}").strip()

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
        manual_assist_enabled=manual_assist_enabled,
        manual_assist_timeout_minutes=manual_assist_timeout_minutes,
        novnc_public_url=novnc_public_url,
        raw=raw,
    )
