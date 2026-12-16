"""Daily Cards activity runner (including multi-pass carousel pagination)."""

from __future__ import annotations

import time

from playwright.sync_api import Page

from ..browser import human_pause
from ..config import AppConfig
from . import click_first_visible, find_first_visible


def _rewind_carousel(page: Page, prev_selectors: list[str], max_steps: int) -> None:
    """Walk backward to the first card in the carousel so sweeps start at card 1."""
    for _ in range(max_steps):
        if not click_first_visible(page, prev_selectors, dry_run=False):
            break
        time.sleep(0.3)


def run_daily_cards(page: Page, cfg: AppConfig, dry_run: bool = False) -> dict[str, int]:
    """Complete all available Daily Cards in the Home carousel across up to 2 passes."""
    section = cfg.activities.get("daily_cards", {})
    if not section.get("enabled", True):
        return {"completed": 0, "skipped": 1}

    url = section.get("url", cfg.portal.get("home_url", "https://app.personifyhealth.com/#/home"))
    max_cards = int(section.get("max_cards", 12))
    container_selectors = section.get("card_container_selectors", ["genesis-frontend-board-card"])
    button_selectors = section.get("complete_button_selectors", [])
    prev_selectors = section.get(
        "prev_card_selectors",
        ["button[aria-label*='previous card' i]", "[id^='vpg-pagination-btn-back-boards-']"],
    )
    next_selectors = section.get("next_card_selectors", [])

    if page.url != url:
        page.goto(url, wait_until="domcontentloaded")
        human_pause(cfg)

    try:
        page.wait_for_selector("genesis-frontend-board-card", timeout=15000)
    except Exception:
        print("[daily_cards] Timed out waiting for genesis-frontend-board-card.")
        return {"completed": 0, "skipped": 0}

    total_completed = 0
    for pass_num in range(1, 3):
        _rewind_carousel(page, prev_selectors, max_cards)
        pass_completed = 0

        for idx in range(max_cards):
            scope = find_first_visible(page, container_selectors)
            if scope is None:
                print("[daily_cards] No visible daily card container found.")
                break

            matched = click_first_visible(scope, button_selectors, dry_run=dry_run)
            if matched:
                pass_completed += 1
                total_completed += 1
                print(
                    f"[daily_cards] {'Would complete' if dry_run else 'Completed'} "
                    f"pass {pass_num} card {idx + 1} ({matched})"
                )
                if not dry_run:
                    human_pause(cfg)

            if not click_first_visible(page, next_selectors, dry_run=False):
                break
            human_pause(cfg, multiplier=0.6)

        if pass_completed == 0 or dry_run:
            break

    return {"completed": total_completed, "skipped": 0}
