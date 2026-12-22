"""Main automation runner, scheduling jitter, state tracking, and alerts."""

from __future__ import annotations

import json
import random
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import Page

from .activities.daily_cards import run_daily_cards
from .activities.journeys import run_journeys
from .activities.quizzes import run_quizzes
from .activities.rewards import fetch_rewards_summary, read_home_points
from .activities.trackers import run_trackers
from .browser import (
    attempt_auto_login,
    get_or_create_page,
    is_login_required,
    open_persistent_context,
    wait_for_auth_or_dashboard,
)
from .config import AppConfig
from .notifier import send_discord_notification


def _already_ran_today(cfg: AppConfig) -> bool:
    if not cfg.state_file.exists():
        return False
    try:
        data = json.loads(cfg.state_file.read_text(encoding="utf-8"))
        return data.get("last_success_date") == datetime.now().strftime("%Y-%m-%d")
    except Exception:
        return False


def _mark_ran_today(
    cfg: AppConfig,
    summary: dict[str, int],
    rewards: dict[str, Any] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "last_success_date": datetime.now().strftime("%Y-%m-%d"),
        "last_run_at": datetime.now().isoformat(timespec="seconds"),
        "summary": summary,
    }
    if rewards:
        payload["rewards"] = rewards
    cfg.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _format_rewards_fields(rewards: dict[str, Any] | None) -> list[dict[str, object]]:
    """Format Today's Reward Points and Total Reward Points as Discord embed fields."""
    if not rewards:
        return []
    out: list[dict[str, object]] = []
    today_pts = rewards.get("today_points")
    total_pts = rewards.get("total_points")
    target_pts = rewards.get("target_points")
    cash = rewards.get("rewards_cash")

    if today_pts is not None:
        out.append({"name": "Today's Reward Points", "value": f"{today_pts:,} pts", "inline": True})

    if total_pts is not None:
        total_str = f"{total_pts:,} / {target_pts:,} pts" if target_pts is not None else f"{total_pts:,} pts"
        if cash:
            total_str = f"{total_str} ({cash} cash)"
        out.append({"name": "Total Reward Points", "value": total_str, "inline": True})
    return out


def _apply_window_jitter(cfg: AppConfig) -> None:
    jitter = max(0, cfg.schedule_jitter_minutes)
    if jitter <= 0:
        return
    delay_sec = random.randint(0, jitter * 2 * 60)
    print(f"[runner] Window jitter active: sleeping {delay_sec // 60}m {delay_sec % 60}s before starting...")
    time.sleep(delay_sec)


def _capture_failure_screenshot(page: Page, cfg: AppConfig, name: str) -> Path | None:
    try:
        path = cfg.screenshot_dir / f"{name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        page.screenshot(path=str(path), full_page=True)
        return path
    except Exception:
        return None


def run_automation(
    cfg: AppConfig,
    force: bool = False,
    dry_run: bool = False,
    headless: bool = True,
    window_jitter: bool = False,
) -> int:
    """Execute the configured Personify Health activities. Returns process exit code."""
    if not force and not dry_run and _already_ran_today(cfg):
        print("[runner] Already completed a successful run today. Use --force to run again.")
        return 0

    if window_jitter and not dry_run:
        _apply_window_jitter(cfg)

    home_url = cfg.portal.get("home_url", "https://app.personifyhealth.com/#/home")
    results: dict[str, int] = {}
    errors: list[str] = []
    error_screenshot: Path | None = None
    rewards_summary: dict[str, Any] | None = None

    with open_persistent_context(cfg, headless=headless) as context:
        page = get_or_create_page(context)
        print(f"[runner] Navigating to {home_url}...")
        page.goto(home_url, wait_until="domcontentloaded")
        state = wait_for_auth_or_dashboard(page, cfg, timeout_sec=20.0)

        if state != "dashboard" and not attempt_auto_login(page, cfg):
            shot = _capture_failure_screenshot(page, cfg, "session_expired")
            msg = (
                "Personify Health session expired or login is required. "
                "Set PERSONIFY_EMAIL/PERSONIFY_PASSWORD or set LOGIN_MODE=true in Portainer to re-auth via noVNC."
            )
            print(f"[runner] ERROR: {msg}")
            send_discord_notification(
                cfg.discord_webhook_url,
                title="Personify Health: Session Expired",
                description=msg,
                color=0xE74C3C,
                screenshot_path=shot,
            )
            return 2

        try:
            start_points = read_home_points(page)
        except Exception:
            start_points = {"total_points": None, "target_points": None}

        steps: list[tuple[str, Callable[[Page, AppConfig, bool], dict[str, int]]]] = [
            ("Daily Cards", run_daily_cards),
            ("Trackers", run_trackers),
            ("Quizzes", run_quizzes),
            ("Journeys", run_journeys),
        ]

        for label, fn in steps:
            if is_login_required(page, cfg):
                err_msg = f"{label}: Session redirected to login ({page.url})"
                errors.append(err_msg)
                print(f"[runner] Error in {err_msg}")
                if error_screenshot is None:
                    error_screenshot = _capture_failure_screenshot(page, cfg, "session_redirect")
                break
            try:
                outcome = fn(page, cfg, dry_run=dry_run)
                results[label] = outcome.get("completed", 0)
            except Exception as exc:
                err_msg = f"{label}: {exc}"
                errors.append(err_msg)
                print(f"[runner] Error in {err_msg}")
                if error_screenshot is None:
                    error_screenshot = _capture_failure_screenshot(
                        page, cfg, f"error_{label.lower().replace(' ', '_')}"
                    )

        if not is_login_required(page, cfg):
            try:
                rewards_summary = fetch_rewards_summary(page, cfg, start_points=start_points)
            except Exception as exc:
                print(f"[runner] Could not fetch rewards summary: {exc}")

    if not dry_run and not errors:
        _mark_ran_today(cfg, results, rewards=rewards_summary)

    fields = [{"name": k, "value": str(v), "inline": True} for k, v in results.items()]
    reward_fields = _format_rewards_fields(rewards_summary)
    if reward_fields:
        fields.extend(reward_fields)
    if errors:
        send_discord_notification(
            cfg.discord_webhook_url,
            title="Personify Health: Run Completed with Errors",
            description="\n".join(f"- {e}" for e in errors),
            color=0xE67E22,
            fields=fields,
            screenshot_path=error_screenshot,
        )
        return 1

    prefix = "[DRY RUN] " if dry_run else ""
    summary_text = ", ".join(f"{k}: {v}" for k, v in results.items())
    if reward_fields:
        rewards_text = ", ".join(f"{f['name']}: {f['value']}" for f in reward_fields)
        summary_text = f"{summary_text} | {rewards_text}"
    print(f"[runner] {prefix}Completed -> {summary_text}")
    if not dry_run:
        send_discord_notification(
            cfg.discord_webhook_url,
            title="Personify Health: Daily Run Complete",
            description="All enabled activities finished successfully.",
            color=0x2ECC71,
            fields=fields,
        )
    return 0
