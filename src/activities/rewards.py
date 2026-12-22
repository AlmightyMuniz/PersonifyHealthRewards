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


def read_home_points(page: Page) -> dict[str, int | None]:
    """Read current total/target reward points from #earned-value on #/home without navigating."""
    result: dict[str, int | None] = {"total_points": None, "target_points": None}
    try:
        loc = page.locator("#earned-value")
        if loc.count() == 0:
            return result
        text = loc.first.inner_text().strip()
        match = re.search(r"([\d,]+)\s*/\s*([\d,]+)", text)
        if match:
            result["total_points"] = _parse_int(match.group(1))
            result["target_points"] = _parse_int(match.group(2))
            return result
        single = re.search(r"([\d,]+)", text)
        if single:
            result["total_points"] = _parse_int(single.group(1))
    except Exception as exc:
        print(f"[rewards] Could not read #earned-value on home: {exc}")
    return result


def fetch_rewards_summary(
    page: Page,
    cfg: AppConfig,
    start_points: dict[str, int | None] | None = None,
) -> dict[str, Any]:
    """Navigate to Rewards -> Earnings history and return today's and total reward points."""
    start = start_points or {}
    total_points: int | None = start.get("total_points")
    target_points: int | None = start.get("target_points")
    rewards_cash: str | None = None
    today_points: int | None = None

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

        # Optional next-milestone fallback from page body text
        if target_points is None:
            try:
                body_earn = page.locator("body").inner_text()
                m_target = re.search(r"Almost There!\s*([\d,]+)\s*Points", body_earn, re.IGNORECASE)
                if m_target:
                    target_points = _parse_int(m_target.group(1))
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
            body_norm = ""
            deadline = time.time() + 10.0
            while time.time() < deadline:
                try:
                    raw = page.locator("body").inner_text()
                    body_norm = " ".join(raw.split())
                    if "total points" in body_norm.lower() or "my points for" in body_norm.lower():
                        history_loaded = True
                        break
                except Exception:
                    pass
                time.sleep(0.5)

            if history_loaded:
                # Allow any remaining day rows inside the panel to finish rendering
                time.sleep(0.8)
                body_norm = " ".join(page.locator("body").inner_text().split())
                now = datetime.now()
                mon = now.strftime("%b").upper()
                day_variants = list(dict.fromkeys([f"{mon} {now.day}", f"{mon} {now.strftime('%d')}"]))
                for d in day_variants:
                    m_today = re.search(
                        rf"\b{re.escape(d)}\s+Total\s+Points\s+([\d,]+)\b",
                        body_norm,
                        re.IGNORECASE,
                    )
                    if m_today:
                        today_points = _parse_int(m_today.group(1))
                        break
                if today_points is None:
                    today_points = 0
    except Exception as exc:
        print(f"[rewards] Error reading rewards summary: {exc}")

    # Last-resort fallback: delta between start and end total points
    start_total = start.get("total_points")
    if today_points is None and total_points is not None and start_total is not None:
        today_points = max(0, total_points - start_total)

    today_label = f"{today_points:,} pts" if today_points is not None else "unavailable"
    if total_points is not None and target_points is not None:
        total_label = f"{total_points:,} / {target_points:,} pts"
    elif total_points is not None:
        total_label = f"{total_points:,} pts"
    else:
        total_label = "unavailable"
    cash_suffix = f" ({rewards_cash} cash)" if rewards_cash else ""
    print(f"[rewards] Today: {today_label} | Total: {total_label}{cash_suffix}")

    return {
        "today_points": today_points,
        "total_points": total_points,
        "target_points": target_points,
        "rewards_cash": rewards_cash,
    }
