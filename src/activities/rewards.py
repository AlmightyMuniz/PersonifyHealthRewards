"""Rewards points reader for Home header and Rewards / Earnings History."""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

from playwright.sync_api import Page

from ..config import AppConfig
from . import dismiss_modals


def _parse_int(raw: str) -> int | None:
    cleaned = raw.replace(",", "").strip()
    return int(cleaned) if cleaned.isdigit() else None


def parse_home_points_text(text: str) -> dict[str, int | None]:
    """Parse '#earned-value' text such as '15,590 / 20,000' into total/target integers."""
    result: dict[str, int | None] = {"total_points": None, "target_points": None}
    if not text:
        return result
    match = re.search(r"([\d,]+)\s*/\s*([\d,]+)", text)
    if match:
        result["total_points"] = _parse_int(match.group(1))
        result["target_points"] = _parse_int(match.group(2))
        return result
    single = re.search(r"([\d,]+)", text)
    if single:
        result["total_points"] = _parse_int(single.group(1))
    return result


def parse_rewards_page_meta(
    body_text: str,
    achieved_level_count: int | None = None,
) -> dict[str, Any]:
    """Parse countdown, next milestone, and level metadata from #/my-rewards/earn text."""
    norm = " ".join((body_text or "").split())

    days_left: int | None = None
    m_days = re.search(r"(\d+)\s+days?\s+left\s+to\s+earn", norm, re.IGNORECASE)
    if not m_days:
        m_days = re.search(r"(\d+)\s+days?\s+left", norm, re.IGNORECASE)
    if m_days:
        days_left = _parse_int(m_days.group(1))

    next_level: str | None = None
    m_next_lvl = re.search(r"(Level\s+\d+)\s*:\s*Almost\s+There", norm, re.IGNORECASE)
    if m_next_lvl:
        next_level = " ".join(m_next_lvl.group(1).split()).title()

    target_points: int | None = None
    m_target = re.search(r"Almost\s+There!\s*([\d,]+)\s*Points?", norm, re.IGNORECASE)
    if m_target:
        target_points = _parse_int(m_target.group(1))

    next_reward_cash: str | None = None
    m_next_cash = re.search(
        r"Almost\s+There![^\n]{0,80}?(\$[\d,]+(?:\.\d{2})?)\s*Rewards\s+Cash",
        norm,
        re.IGNORECASE,
    )
    if m_next_cash:
        next_reward_cash = m_next_cash.group(1)

    points_to_next: int | None = None
    m_to_go = re.search(r"([\d,]+)\s+Points?\s+to\s+go", norm, re.IGNORECASE)
    if m_to_go:
        points_to_next = _parse_int(m_to_go.group(1))

    current_level: int | None = None
    if achieved_level_count is not None and achieved_level_count > 0:
        current_level = achieved_level_count
    else:
        done_levels = re.findall(r"Level\s+\d+\s*:\s*Done!", norm, re.IGNORECASE)
        if done_levels:
            current_level = len(done_levels)

    return {
        "days_left": days_left,
        "next_level": next_level,
        "target_points": target_points,
        "next_reward_cash": next_reward_cash,
        "points_to_next": points_to_next,
        "current_level": current_level,
    }


def parse_earnings_history_today(
    body_text: str,
    now: datetime | None = None,
) -> int | None:
    """Parse today's 'MON DD Total Points N' from Earnings history body text."""
    norm = " ".join((body_text or "").split())
    lowered = norm.lower()
    if "total points" not in lowered and "my points for" not in lowered:
        return None

    ref = now or datetime.now()
    mon = ref.strftime("%b").upper()
    day_variants = list(dict.fromkeys([f"{mon} {ref.day}", f"{mon} {ref.strftime('%d')}"]))
    for d in day_variants:
        m_today = re.search(
            rf"\b{re.escape(d)}\s+Total\s+Points\s+([\d,]+)\b",
            norm,
            re.IGNORECASE,
        )
        if m_today:
            return _parse_int(m_today.group(1))
    return 0


def read_home_points(page: Page) -> dict[str, int | None]:
    """Read current total/target reward points from #earned-value on #/home without navigating."""
    try:
        loc = page.locator("#earned-value")
        if loc.count() == 0:
            return {"total_points": None, "target_points": None}
        return parse_home_points_text(loc.first.inner_text().strip())
    except Exception as exc:
        print(f"[rewards] Could not read #earned-value on home: {exc}")
        return {"total_points": None, "target_points": None}


def format_milestone_text(rewards: dict[str, Any]) -> str:
    """Format compact next-milestone & quarter countdown text for logs and Discord."""
    parts: list[str] = []
    pts_to_next = rewards.get("points_to_next")
    next_level = rewards.get("next_level")
    next_cash = rewards.get("next_reward_cash")
    days_left = rewards.get("days_left")

    if pts_to_next is not None:
        if next_level and next_cash:
            parts.append(f"{pts_to_next:,} pts to {next_level} ({next_cash})")
        elif next_level:
            parts.append(f"{pts_to_next:,} pts to {next_level}")
        else:
            parts.append(f"{pts_to_next:,} pts to next reward")

    if days_left is not None:
        parts.append(f"{days_left}d left")

    return " • ".join(parts)


def fetch_rewards_summary(
    page: Page,
    cfg: AppConfig,
    start_points: dict[str, int | None] | None = None,
) -> dict[str, Any]:
    """Navigate to Rewards -> Earnings history and return points, cash, level, and countdown."""
    start = start_points or {}
    total_points: int | None = start.get("total_points")
    target_points: int | None = start.get("target_points")
    rewards_cash: str | None = None
    today_points: int | None = None
    meta: dict[str, Any] = {
        "days_left": None,
        "next_level": None,
        "target_points": None,
        "next_reward_cash": None,
        "points_to_next": None,
        "current_level": None,
    }

    rewards_url = cfg.portal.get("rewards_url", "https://app.personifyhealth.com/#/my-rewards/earn")

    # Give backend a moment to credit points from activities completed seconds ago
    time.sleep(2.0)

    try:
        page.goto(rewards_url, wait_until="domcontentloaded")
        try:
            page.wait_for_selector(
                "#MyEarnings, .rewards-progress-bar-points-popover-content",
                timeout=15000,
            )
        except Exception:
            print("[rewards] Timed out waiting for Rewards page elements.")
            return {
                "today_points": None,
                "total_points": total_points,
                "target_points": target_points,
                "rewards_cash": None,
                **{k: v for k, v in meta.items() if k != "target_points"},
            }
        time.sleep(1.0)
        dismiss_modals(page)

        # Read updated total points from progress bar popover
        popover = page.locator(".rewards-progress-bar-points-popover-content")
        if popover.count() > 0:
            pop_text = popover.first.inner_text().strip()
            m_total = re.search(r"([\d,]+)\s*Points?", pop_text, re.IGNORECASE)
            if m_total:
                total_points = _parse_int(m_total.group(1))

        # Fall back to header #earned-value if needed
        if total_points is None or target_points is None:
            hdr = read_home_points(page)
            if total_points is None:
                total_points = hdr.get("total_points")
            if target_points is None:
                target_points = hdr.get("target_points")

        # Parse milestone, level, and quarter countdown metadata before switching tabs
        achieved_count: int | None = None
        try:
            cnt = page.locator(".rewards-progress-bar-level.achieved").count()
            achieved_count = cnt if cnt > 0 else None
        except Exception:
            pass
        try:
            body_earn = page.locator("body").inner_text()
            meta = parse_rewards_page_meta(body_earn, achieved_level_count=achieved_count)
            if target_points is None and meta.get("target_points") is not None:
                target_points = meta["target_points"]
        except Exception:
            pass

        # Optional Rewards Cash balance
        cash_loc = page.locator("#amount-to-spend")
        if cash_loc.count() > 0:
            cash_text = cash_loc.first.inner_text().strip()
            m_cash = re.search(r"(\$[\d,]+(?:\.\d{2})?)", cash_text)
            if m_cash:
                rewards_cash = m_cash.group(1)

        # Click Earnings history tab (#MyEarnings) and read today's Total Points
        my_earnings_tab = page.locator("#MyEarnings")
        if my_earnings_tab.count() > 0 and my_earnings_tab.first.is_visible():
            my_earnings_tab.first.click()
            history_loaded = False
            deadline = time.time() + 10.0
            while time.time() < deadline:
                try:
                    raw = page.locator("body").inner_text()
                    lowered = raw.lower()
                    if "total points" in lowered or "my points for" in lowered:
                        history_loaded = True
                        break
                except Exception:
                    pass
                time.sleep(0.5)

            if history_loaded:
                time.sleep(0.8)
                today_points = parse_earnings_history_today(page.locator("body").inner_text())
    except Exception as exc:
        print(f"[rewards] Error reading rewards summary: {exc}")

    # Last-resort fallback: delta between start and end total points
    start_total = start.get("total_points")
    if today_points is None and total_points is not None and start_total is not None:
        today_points = max(0, total_points - start_total)

    summary: dict[str, Any] = {
        "today_points": today_points,
        "total_points": total_points,
        "target_points": target_points,
        "rewards_cash": rewards_cash,
        "days_left": meta.get("days_left"),
        "points_to_next": meta.get("points_to_next"),
        "next_level": meta.get("next_level"),
        "next_reward_cash": meta.get("next_reward_cash"),
        "current_level": meta.get("current_level"),
    }

    today_label = f"{today_points:,} pts" if today_points is not None else "unavailable"
    if total_points is not None and target_points is not None:
        total_label = f"{total_points:,} / {target_points:,} pts"
    elif total_points is not None:
        total_label = f"{total_points:,} pts"
    else:
        total_label = "unavailable"
    cash_suffix = f" ({rewards_cash} cash)" if rewards_cash else ""
    milestone_text = format_milestone_text(summary)
    milestone_suffix = f" | Next: {milestone_text}" if milestone_text else ""
    print(f"[rewards] Today: {today_label} | Total: {total_label}{cash_suffix}{milestone_suffix}")

    return summary
