"""Journeys activity runner."""

from __future__ import annotations

from playwright.sync_api import Page

from ..browser import human_pause
from ..config import AppConfig
from . import click_first_visible, find_first_visible


def run_journeys(page: Page, cfg: AppConfig, dry_run: bool = False) -> dict[str, int]:
    """Open the active Journey and advance available daily steps."""
    section = cfg.activities.get("journeys", {})
    if not section.get("enabled", True):
        return {"completed": 0, "skipped": 1}

    url = section.get("url", "https://app.personifyhealth.com/#/journeys")
    max_steps = int(section.get("max_steps", 5))
    active_selectors = section.get("active_journey_selectors", ["a.journey-tile"])
    completed_selectors = section.get("completed_selectors", ["#completion-message-header:has-text('Completed')"])
    checklist_selectors = section.get("checklist_item_selectors", ["[id^='journeyChecklistItem']"])
    button_selectors = section.get("step_button_selectors", [])

    page.goto(url, wait_until="domcontentloaded")
    try:
        page.wait_for_selector("a.journey-tile", timeout=15000)
    except Exception:
        print("[journeys] No active journey tile found.")
        return {"completed": 0, "skipped": 0}
    human_pause(cfg, multiplier=0.8)

    if not click_first_visible(page, active_selectors, dry_run=False):
        print("[journeys] No clickable active journey tile found.")
        return {"completed": 0, "skipped": 0}

    try:
        page.wait_for_selector(
            "#journey-step-name-id, #completion-message-header, [id^='journeyChecklistItem']",
            timeout=15000,
        )
    except Exception:
        print("[journeys] Timed out waiting for journey step details.")
        return {"completed": 0, "skipped": 0}
    human_pause(cfg, multiplier=0.8)

    if find_first_visible(page, completed_selectors) is not None:
        print("[journeys] Today's Journey step is already completed.")
        return {"completed": 0, "skipped": 0}

    completed = 0
    for _ in range(max_steps):
        matched = click_first_visible(page, checklist_selectors, dry_run=dry_run) or click_first_visible(
            page, button_selectors, dry_run=dry_run
        )
        if not matched:
            break
        completed += 1
        print(f"[journeys] {'Would advance' if dry_run else 'Advanced'} journey step ({matched})")
        if dry_run:
            break
        human_pause(cfg)

    return {"completed": completed, "skipped": 0}
