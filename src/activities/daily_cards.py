"""Daily Cards activity runner (including multi-pass carousel pagination and True/False cards)."""

from __future__ import annotations

import time

from playwright.sync_api import Locator, Page

from ..browser import human_pause
from ..config import AppConfig
from . import click_first_visible, dismiss_modals, find_first_visible


def _rewind_carousel(page: Page, prev_selectors: list[str], max_steps: int) -> None:
    """Walk backward to the first card in the carousel so sweeps start at card 1."""
    for _ in range(max_steps):
        if not click_first_visible(page, prev_selectors, dry_run=False):
            break
        time.sleep(0.3)


def _is_card_completed(scope: Locator) -> bool:
    """Return True if the active board card already displays a completed badge."""
    try:
        return scope.locator("#daily-card-completed-btn:visible, button.is-completed:visible").count() > 0
    except Exception:
        return False


def _get_card_title(scope: Locator) -> str:
    """Return the visible heading text of the active board card, if present."""
    try:
        title_loc = scope.locator("#daily-card-title, #announcement-card-title, h2.card-title")
        if title_loc.count() > 0:
            return title_loc.first.inner_text().strip()
    except Exception:
        pass
    return ""


def _wait_for_board_cards(page: Page, timeout_ms: int = 30000) -> bool:
    """Wait for the Home card carousel to render, reloading once if it stalls."""
    for attempt in range(2):
        try:
            page.wait_for_selector("genesis-frontend-board-card", timeout=timeout_ms)
            return True
        except Exception:
            if attempt == 0:
                print(
                    f"[daily_cards] Timed out waiting for genesis-frontend-board-card "
                    f"after {timeout_ms // 1000}s; reloading page and retrying once..."
                )
                try:
                    page.reload(wait_until="domcontentloaded")
                except Exception as exc:
                    print(f"[daily_cards] Reload failed: {exc}")
                    return False
    print(f"[daily_cards] Timed out waiting for genesis-frontend-board-card after reload ({timeout_ms // 1000}s).")
    return False


def run_daily_cards(page: Page, cfg: AppConfig, dry_run: bool = False) -> dict[str, int]:
    """Complete all available Daily Cards in the Home carousel across up to 2 passes."""
    section = cfg.activities.get("daily_cards", {})
    if not section.get("enabled", True):
        return {"completed": 0, "skipped": 1}

    url = section.get("url", cfg.portal.get("home_url", "https://app.personifyhealth.com/#/home"))
    max_cards = int(section.get("max_cards", 12))
    card_wait_timeout_ms = int(section.get("card_wait_timeout_ms", 30000))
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

    if not _wait_for_board_cards(page, timeout_ms=card_wait_timeout_ms):
        return {"completed": 0, "skipped": 0, "timed_out": 1}

    human_pause(cfg, multiplier=0.8)
    dismiss_modals(page)

    total_completed = 0
    pass1_diagnostics: list[str] = []
    for pass_num in range(1, 3):
        _rewind_carousel(page, prev_selectors, max_cards)
        pass_completed = 0

        for idx in range(max_cards):
            dismiss_modals(page)
            scope = find_first_visible(page, container_selectors)
            if scope is None:
                print("[daily_cards] No visible daily card container found.")
                break

            before_title = _get_card_title(scope)
            if pass_num == 1:
                completed_flag = _is_card_completed(scope)
                pass1_diagnostics.append(
                    f"card {idx + 1}: '{before_title or '<untitled>'}' "
                    f"(completed={completed_flag})"
                )

            card_acted = False
            auto_advanced = False
            for step in range(2):
                if _is_card_completed(scope):
                    break
                matched = click_first_visible(scope, button_selectors, dry_run=dry_run)
                if not matched:
                    break
                card_acted = True
                title_label = f" '{before_title}'" if before_title else ""
                print(
                    f"[daily_cards] {'Would click' if dry_run else 'Clicked'} "
                    f"pass {pass_num} card {idx + 1} step {step + 1}{title_label} ({matched})"
                )
                if dry_run:
                    break
                human_pause(cfg, multiplier=0.8)
                dismiss_modals(page)
                after_scope = find_first_visible(page, container_selectors)
                after_title = _get_card_title(after_scope) if after_scope is not None else ""
                if before_title and after_title and after_title != before_title:
                    auto_advanced = True
                    break

            if card_acted:
                pass_completed += 1
                total_completed += 1

            if auto_advanced:
                continue

            if not click_first_visible(page, next_selectors, dry_run=False):
                break
            human_pause(cfg, multiplier=0.6)

        if pass_completed == 0 or dry_run:
            break

    if total_completed == 0 and pass1_diagnostics:
        print(f"[daily_cards] No actions taken. Seen in pass 1: {'; '.join(pass1_diagnostics)}")

    return {"completed": total_completed, "skipped": 0}
