"""Journeys activity runner."""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Page

from ..browser import human_pause
from ..config import AppConfig
from . import click_first_visible, dismiss_modals, find_first_visible

_DEFAULT_ACTIVE_SELECTORS = [
    ".journeys-list-tile-collection-container:has(#my-journeys-title) a.journey-tile",
]
_DEFAULT_COMPLETED_SELECTORS = [
    "#completion-message-header:has-text('Completed')",
    "#come-back-tomorrow-text",
]
_DEFAULT_START_SELECTORS = [
    "#start-journey-button",
    "button:has-text('Start')",
    "button:has-text('Accept')",
]
_AVAILABLE_TILE_SELECTOR = (
    ".journeys-list-tile-collection-container"
    ":not(:has(#my-journeys-title))"
    ":not(:has(#revisit-a-journey-title)) "
    "a.journey-tile"
)


def _advance_current_journey(
    page: Page,
    cfg: AppConfig,
    completed_selectors: list[str],
    checklist_selectors: list[str],
    button_selectors: list[str],
    max_steps: int,
    dry_run: bool,
) -> int:
    """Wait for the active journey view to load and advance today's steps."""
    try:
        page.wait_for_selector(
            "#journey-step-name-id, #completion-message-header, [id^='journeyChecklistItem']",
            timeout=15000,
        )
    except Exception:
        print("[journeys] Timed out waiting for journey step details.")
        return 0
    human_pause(cfg, multiplier=0.8)
    dismiss_modals(page)

    if find_first_visible(page, completed_selectors) is not None:
        print("[journeys] Today's Journey step is already completed.")
        return 0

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
        dismiss_modals(page)

    return completed


def _has_replace_warning_modal(page: Page) -> bool:
    """Return True if starting a journey popped up a warning about replacing an active one."""
    try:
        modal = page.locator("modal-container[role='dialog']:visible, [role='dialog'].modal.show:visible")
        if modal.count() == 0:
            return False
        text = modal.first.inner_text().lower()
        if "one journey at a time" in text or "end your current" in text:
            cancel_btn = modal.first.locator(
                "button:has-text('Cancel'):visible, button:has-text('No'):visible, button:has-text('Close'):visible"
            )
            if cancel_btn.count() > 0:
                cancel_btn.first.click()
            else:
                page.keyboard.press("Escape")
            return True
    except Exception:
        pass
    return False


def _accept_new_journey(page: Page, cfg: AppConfig, section: dict[str, Any], dry_run: bool) -> bool:
    """Pick and accept a new Journey when no active journey is currently in progress."""
    url = section.get("url", "https://app.personifyhealth.com/#/journeys")
    active_selectors = section.get("active_journey_selectors", _DEFAULT_ACTIVE_SELECTORS)
    start_selectors = section.get("start_journey_selectors", _DEFAULT_START_SELECTORS)

    if page.url != url:
        page.goto(url, wait_until="domcontentloaded")
        try:
            page.wait_for_selector(".journeys-list-tile-collection-container", timeout=15000)
        except Exception:
            print("[journeys] Timed out waiting for journeys list to load.")
            return False
        human_pause(cfg, multiplier=0.8)
        dismiss_modals(page)

    # Never overwrite an active in-progress journey
    if find_first_visible(page, active_selectors) is not None:
        return False

    tiles = page.locator(_AVAILABLE_TILE_SELECTOR)
    try:
        count = tiles.count()
    except Exception:
        return False

    new_candidate = None
    fallback_candidate = None
    for idx in range(count):
        tile = tiles.nth(idx)
        try:
            if not tile.is_visible():
                continue
            raw_text = " ".join(tile.inner_text().split())
            lower_text = raw_text.lower()
            if "days complete" in lower_text or "last completed" in lower_text:
                continue
            title = (tile.get_attribute("id") or raw_text).strip()
            if fallback_candidate is None:
                fallback_candidate = (tile, title)
            if lower_text.endswith(" new") or " new " in lower_text:
                new_candidate = (tile, title)
                break
        except Exception:
            continue

    chosen = new_candidate or fallback_candidate
    if chosen is None:
        print("[journeys] No available unstarted journey tile found.")
        return False

    tile, title = chosen
    tile.scroll_into_view_if_needed()
    tile.click()

    try:
        page.wait_for_selector("#start-journey-button, button:has-text('Start')", timeout=10000)
    except Exception:
        print(f"[journeys] Start button did not appear for journey '{title}'.")
        return False
    human_pause(cfg, multiplier=0.6)

    if dry_run:
        print(f"[journeys] Would accept new journey '{title}'")
        return True

    matched = click_first_visible(page, start_selectors, dry_run=False)
    if not matched:
        print(f"[journeys] Could not click Start button for journey '{title}'.")
        return False

    human_pause(cfg, multiplier=0.8)
    if _has_replace_warning_modal(page):
        print(f"[journeys] Aborted accepting '{title}' because another journey is active.")
        return False

    try:
        page.wait_for_selector(
            "#journey-step-name-id, [id^='journeyChecklistItem'], button:has-text('Got it'), #completion-message-header",
            timeout=15000,
        )
    except Exception:
        print(f"[journeys] Accepted '{title}' but timed out waiting for step page.")
        return True

    print(f"[journeys] Accepted new journey '{title}' ({matched})")
    return True


def run_journeys(page: Page, cfg: AppConfig, dry_run: bool = False) -> dict[str, int]:
    """Open the active Journey, advance daily steps, and accept a new Journey if none is active."""
    section = cfg.activities.get("journeys", {})
    if not section.get("enabled", True):
        return {"completed": 0, "skipped": 1}

    url = section.get("url", "https://app.personifyhealth.com/#/journeys")
    max_steps = int(section.get("max_steps", 5))
    auto_accept_new = bool(section.get("auto_accept_new", True))
    active_selectors = section.get("active_journey_selectors", _DEFAULT_ACTIVE_SELECTORS)
    completed_selectors = section.get("completed_selectors", _DEFAULT_COMPLETED_SELECTORS)
    checklist_selectors = section.get("checklist_item_selectors", ["[id^='journeyChecklistItem']"])
    button_selectors = section.get("step_button_selectors", [])

    page.goto(url, wait_until="domcontentloaded")
    try:
        page.wait_for_selector(".journeys-list-tile-collection-container, a.journey-tile", timeout=15000)
    except Exception:
        print("[journeys] No journey sections or tiles found.")
        return {"completed": 0, "skipped": 0}
    human_pause(cfg, multiplier=0.8)
    dismiss_modals(page)

    completed = 0
    has_active = click_first_visible(page, active_selectors, dry_run=False) is not None

    if has_active:
        completed += _advance_current_journey(
            page, cfg, completed_selectors, checklist_selectors, button_selectors, max_steps, dry_run
        )
        # If the active journey just finished its final day, check whether #my-journeys-title is now empty
        if completed > 0 and not dry_run and auto_accept_new:
            come_back = find_first_visible(page, ["#come-back-tomorrow-text"])
            if come_back is None:
                if _accept_new_journey(page, cfg, section, dry_run=False):
                    completed += 1
                    completed += _advance_current_journey(
                        page, cfg, completed_selectors, checklist_selectors, button_selectors, max_steps, dry_run=False
                    )
        return {"completed": completed, "skipped": 0}

    if auto_accept_new:
        if _accept_new_journey(page, cfg, section, dry_run=dry_run):
            completed += 1
            if not dry_run:
                completed += _advance_current_journey(
                    page, cfg, completed_selectors, checklist_selectors, button_selectors, max_steps, dry_run=False
                )
    else:
        print("[journeys] No active journey found and auto_accept_new is disabled.")

    return {"completed": completed, "skipped": 0}
