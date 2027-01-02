"""Main automation runner, locking, pruning, retries, state tracking, and alerts."""

from __future__ import annotations

import json
import random
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:  # Windows local runs
    fcntl = None  # type: ignore[assignment]

from playwright.sync_api import Page

from .activities.daily_cards import run_daily_cards
from .activities.journeys import run_journeys
from .activities.quizzes import run_quizzes
from .activities.rewards import fetch_rewards_summary, format_milestone_text, read_home_points
from .activities.trackers import run_trackers
from .browser import (
    attempt_auto_login,
    get_or_create_page,
    is_authenticated_dashboard,
    is_login_required,
    open_persistent_context,
    wait_for_auth_or_dashboard,
)
from .config import AppConfig
from .manual_assist import build_assist_url, is_manual_assist_available, wait_for_manual_assist
from .notifier import send_discord_notification


def _read_run_state(cfg: AppConfig) -> dict[str, Any]:
    if not cfg.state_file.exists():
        return {}
    try:
        data = json.loads(cfg.state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _already_ran_today(cfg: AppConfig) -> bool:
    return _read_run_state(cfg).get("last_success_date") == datetime.now().strftime("%Y-%m-%d")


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


@contextmanager
def _acquire_run_lock(cfg: AppConfig) -> Iterator[bool]:
    """Prevent overlapping runs from corrupting the persistent Chromium profile."""
    if fcntl is None:
        yield True
        return
    lock_path = cfg.data_dir / ".run.lock"
    fh = lock_path.open("a+", encoding="utf-8")
    acquired = False
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        fh.close()


def _prune_old_screenshots(screenshot_dir: Path, max_age_days: int = 14) -> int:
    """Delete PNG screenshots older than max_age_days. Returns count removed."""
    removed = 0
    if not screenshot_dir.exists():
        return 0
    cutoff = time.time() - (max_age_days * 86400)
    try:
        for path in screenshot_dir.glob("*.png"):
            try:
                if path.is_file() and path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except Exception:
                continue
    except Exception:
        return removed
    if removed:
        print(f"[runner] Pruned {removed} screenshot(s) older than {max_age_days} days.")
    return removed


def _trim_log_file(log_path: Path, max_bytes: int = 1_000_000, keep_lines: int = 2000) -> bool:
    """Keep background log bounded when it exceeds max_bytes."""
    try:
        if not log_path.exists() or log_path.stat().st_size <= max_bytes:
            return False
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        trimmed = "\n".join(lines[-keep_lines:]) + "\n"
        log_path.write_text(trimmed, encoding="utf-8")
        print(f"[runner] Trimmed {log_path.name} to last {min(len(lines), keep_lines)} lines.")
        return True
    except Exception:
        return False


def _format_rewards_fields(rewards: dict[str, Any] | None) -> list[dict[str, object]]:
    """Format Today's Points, Total Points, and Next Milestone as Discord embed fields."""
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

    milestone_text = format_milestone_text(rewards)
    if milestone_text:
        out.append({"name": "Next Milestone", "value": milestone_text, "inline": False})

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


def _pause_for_error(
    page: Page,
    cfg: AppConfig,
    title: str,
    detail: str,
    screenshot_name: str,
    allow_skip: bool = True,
    auto_detect_login: bool = False,
) -> tuple[str, Path | None]:
    """Send a Discord alert with live VNC link and pause for manual intervention."""
    shot = _capture_failure_screenshot(page, cfg, screenshot_name)
    can_assist = is_manual_assist_available(cfg)
    assist_url = build_assist_url(cfg)

    desc = detail
    if can_assist:
        desc = (
            f"{detail}\n\n"
            f"👉 **[Open Live Browser to Fix]({assist_url})**\n"
            f"Paused for up to **{cfg.manual_assist_timeout_minutes} minutes** waiting for you."
        )

    send_discord_notification(
        cfg.discord_webhook_url,
        title=title,
        description=desc,
        color=0xE74C3C if not allow_skip else 0xE67E22,
        screenshot_path=shot,
        url=assist_url if can_assist else None,
    )

    if not can_assist:
        return "unavailable", shot

    auto_fn = (lambda: is_authenticated_dashboard(page, cfg)) if auto_detect_login else None
    action = wait_for_manual_assist(
        cfg,
        title=title,
        detail=detail,
        allow_skip=allow_skip,
        auto_detect_fn=auto_fn,
    )
    return action, shot


def _daily_cards_zero_warning(timed_out: bool) -> str:
    if timed_out:
        return (
            "Daily Cards timed out waiting for the Home card carousel to load "
            "(check screenshot for a loading spinner or outage)."
        )
    return (
        "Daily Cards returned 0 on the first run of the day "
        "(check screenshot for a new modal or selector change)."
    )


def _build_description(base: str, level_up_line: str | None = None, warnings: list[str] | None = None) -> str:
    parts: list[str] = []
    if level_up_line:
        parts.append(level_up_line)
    if warnings:
        parts.extend(f"- {w}" for w in warnings)
    elif base:
        parts.append(base)
    return "\n".join(parts)


def run_automation(
    cfg: AppConfig,
    force: bool = False,
    dry_run: bool = False,
    headless: bool = True,
    window_jitter: bool = False,
) -> int:
    """Execute the configured Personify Health activities. Returns process exit code."""
    with _acquire_run_lock(cfg) as acquired:
        if not acquired:
            print("[runner] Another run is already in progress; exiting.")
            return 0

        _prune_old_screenshots(cfg.screenshot_dir)
        _trim_log_file(cfg.data_dir / "background_log.txt")

        ran_today_before = _already_ran_today(cfg)
        prev_state = _read_run_state(cfg)
        if not force and not dry_run and ran_today_before:
            print("[runner] Already completed a successful run today. Use --force to run again.")
            return 0

        if window_jitter and not dry_run:
            _apply_window_jitter(cfg)

        home_url = cfg.portal.get("home_url", "https://app.personifyhealth.com/#/home")
        results: dict[str, int] = {}
        errors: list[str] = []
        warnings: list[str] = []
        error_screenshot: Path | None = None
        warning_screenshot: Path | None = None
        rewards_summary: dict[str, Any] | None = None

        with open_persistent_context(cfg, headless=headless) as context:
            page = get_or_create_page(context)
            print(f"[runner] Navigating to {home_url}...")
            page.goto(home_url, wait_until="domcontentloaded")
            state = wait_for_auth_or_dashboard(page, cfg, timeout_sec=20.0)

            if state != "dashboard" and not attempt_auto_login(page, cfg):
                msg = (
                    "Personify Health session expired or login is required. "
                    "Sign in via the live browser link to resume automatically."
                )
                print(f"[runner] ERROR: {msg}")
                action, _ = _pause_for_error(
                    page,
                    cfg,
                    title="Personify Health: Session Expired",
                    detail=msg,
                    screenshot_name="session_expired",
                    allow_skip=False,
                    auto_detect_login=True,
                )
                if action in ("retry", "auto_resolved") and is_authenticated_dashboard(page, cfg):
                    print("[runner] Session restored via manual assist; continuing run.")
                elif action in ("retry", "auto_resolved"):
                    # Wait briefly in case redirect/dashboard is still rendering after user clicked Resume
                    if wait_for_auth_or_dashboard(page, cfg, timeout_sec=15.0) == "dashboard":
                        print("[runner] Session restored via manual assist; continuing run.")
                    else:
                        print("[runner] Still not on authenticated dashboard after manual assist; exiting.")
                        return 2
                else:
                    if action == "timeout":
                        send_discord_notification(
                            cfg.discord_webhook_url,
                            title="Personify Health: Manual Assist Timed Out",
                            description=f"No response within {cfg.manual_assist_timeout_minutes} minutes. Closing browser.",
                            color=0x95A5A6,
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

            aborted = False
            max_manual_retries = 3
            for label, fn in steps:
                retries = 0
                while True:
                    if is_login_required(page, cfg):
                        err_msg = f"{label}: Session redirected to login ({page.url})"
                        print(f"[runner] Error in {err_msg}")
                        action, shot = _pause_for_error(
                            page,
                            cfg,
                            title=f"Personify Health: Login Needed ({label})",
                            detail=err_msg,
                            screenshot_name="session_redirect",
                            allow_skip=True,
                            auto_detect_login=True,
                        )
                        if error_screenshot is None:
                            error_screenshot = shot
                        if action in ("retry", "auto_resolved") and retries < max_manual_retries:
                            retries += 1
                            continue
                        if action == "skip":
                            warnings.append(f"{label}: skipped manually after login redirect.")
                            break
                        errors.append(err_msg)
                        aborted = True
                        break
                    try:
                        outcome = fn(page, cfg, dry_run=dry_run)
                        results[label] = outcome.get("completed", 0)
                        break
                    except Exception as exc:
                        err_msg = f"{label}: {exc}"
                        print(f"[runner] Error in {err_msg}")
                        if retries < max_manual_retries:
                            action, shot = _pause_for_error(
                                page,
                                cfg,
                                title=f"Personify Health: Error in {label}",
                                detail=err_msg,
                                screenshot_name=f"error_{label.lower().replace(' ', '_')}",
                                allow_skip=True,
                                auto_detect_login=False,
                            )
                            if error_screenshot is None:
                                error_screenshot = shot
                            if action == "retry":
                                retries += 1
                                print(f"[runner] Retrying {label} (attempt {retries}/{max_manual_retries}) after manual assist...")
                                continue
                            if action == "skip":
                                warnings.append(f"{label}: skipped manually after error.")
                                break
                            if action in ("abort", "timeout"):
                                errors.append(f"{err_msg} (manual assist {action})")
                                aborted = True
                                break
                        else:
                            if error_screenshot is None:
                                error_screenshot = _capture_failure_screenshot(
                                    page, cfg, f"error_{label.lower().replace(' ', '_')}"
                                )
                        errors.append(err_msg)
                        break
                if aborted:
                    break

            # Retry Daily Cards once on a fresh day if the first pass returned 0
            if (
                not aborted
                and not dry_run
                and not ran_today_before
                and results.get("Daily Cards", 0) == 0
                and not any(e.startswith("Daily Cards:") for e in errors)
                and not is_login_required(page, cfg)
            ):
                print("[runner] Daily Cards returned 0 on fresh day; reloading home and retrying once...")
                dc_retries = 0
                while True:
                    try:
                        if page.url.rstrip("/") == home_url.rstrip("/"):
                            page.reload(wait_until="domcontentloaded")
                        else:
                            page.goto(home_url, wait_until="domcontentloaded")
                        time.sleep(2.0)
                        retry_outcome = run_daily_cards(page, cfg, dry_run=False)
                        results["Daily Cards"] = retry_outcome.get("completed", 0)
                        if results["Daily Cards"] == 0:
                            warnings.append(
                                _daily_cards_zero_warning(bool(retry_outcome.get("timed_out", 0)))
                            )
                            warning_screenshot = _capture_failure_screenshot(page, cfg, "daily_cards_zero")
                        break
                    except Exception as exc:
                        err_msg = f"Daily Cards (retry): {exc}"
                        print(f"[runner] Error in {err_msg}")
                        if dc_retries < max_manual_retries:
                            action, shot = _pause_for_error(
                                page,
                                cfg,
                                title="Personify Health: Error in Daily Cards (retry)",
                                detail=err_msg,
                                screenshot_name="error_daily_cards_retry",
                                allow_skip=True,
                                auto_detect_login=False,
                            )
                            if error_screenshot is None:
                                error_screenshot = shot
                            if action == "retry":
                                dc_retries += 1
                                continue
                            if action == "skip":
                                warnings.append("Daily Cards (retry): skipped manually after error.")
                                break
                            if action in ("abort", "timeout"):
                                errors.append(f"{err_msg} (manual assist {action})")
                                break
                        else:
                            if error_screenshot is None:
                                error_screenshot = _capture_failure_screenshot(page, cfg, "error_daily_cards_retry")
                        errors.append(err_msg)
                        break

            if not is_login_required(page, cfg):
                try:
                    rewards_summary = fetch_rewards_summary(page, cfg, start_points=start_points)
                except Exception as exc:
                    print(f"[runner] Could not fetch rewards summary: {exc}")

        if not dry_run and not errors:
            _mark_ran_today(cfg, results, rewards=rewards_summary)

        level_up_line: str | None = None
        if rewards_summary:
            cur_lvl = rewards_summary.get("current_level")
            prev_rewards = prev_state.get("rewards") if isinstance(prev_state.get("rewards"), dict) else {}
            prev_lvl = prev_rewards.get("current_level")
            if isinstance(cur_lvl, int) and isinstance(prev_lvl, int) and cur_lvl > prev_lvl:
                level_up_line = f"🎉 Level Up! Reached Level {cur_lvl}!"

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
            if warnings:
                send_discord_notification(
                    cfg.discord_webhook_url,
                    title="Personify Health: Daily Run Complete (Warning)",
                    description=_build_description("", level_up_line=level_up_line, warnings=warnings),
                    color=0xF39C12,
                    fields=fields,
                    screenshot_path=warning_screenshot,
                )
            else:
                send_discord_notification(
                    cfg.discord_webhook_url,
                    title="Personify Health: Daily Run Complete",
                    description=_build_description(
                        "All enabled activities finished successfully.",
                        level_up_line=level_up_line,
                    ),
                    color=0x2ECC71,
                    fields=fields,
                )
        return 0
