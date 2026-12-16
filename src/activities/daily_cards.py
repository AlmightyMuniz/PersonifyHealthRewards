"""Daily Cards activity runner (including carousel pagination)."""

from __future__ import annotations

from playwright.sync_api import Page

from ..browser import human_pause
from ..config import AppConfig
from . import click_first_visible, find_first_visible


def run_daily_cards(page: Page, cfg: AppConfig, dry_run: bool = False) -> dict[str, int]:
    """Complete all available Daily Cards in the Home carousel."""
    section = cfg.activities.get("daily_cards", {})
    if not section.get("enabled", True):
        return {"completed": 0, "skipped": 1}

    url = section.get("url", cfg.portal.get("home_url", "https://app.personifyhealth.com/#/home"))
    max_cards = int(section.get("max_cards", 6))
    container_selectors = section.get("card_container_selectors", ["genesis-frontend-board-card"])
    button_selectors = section.get("complete_button_selectors", [])
    next_selectors = section.get("next_card_selectors", [])

    if page.url != url:
        page.goto(url, wait_until="domcontentloaded")
        human_pause(cfg)

    try:
        page.wait_for_selector("genesis-frontend-board-card", timeout=15000)
    except Exception:
        print("[daily_cards] Timed out waiting for genesis-frontend-board-card.")
        return {"completed": 0, "skipped": 0}

    completed = 0
    for idx in range(max_cards):
        scope = find_first_visible(page, container_selectors)
        if scope is None:
            print("[daily_cards] No visible daily card container found.")
            break

        matched = click_first_visible(scope, button_selectors, dry_run=dry_run)
        if matched:
            completed += 1
            print(f"[daily_cards] {'Would complete' if dry_run else 'Completed'} card {idx + 1} ({matched})")
            if not dry_run:
                human_pause(cfg)

        # Advance to the next card in the carousel
        if not click_first_visible(page, next_selectors, dry_run=False):
            break
        human_pause(cfg, multiplier=0.7)

    return {"completed": completed, "skipped": 0}
