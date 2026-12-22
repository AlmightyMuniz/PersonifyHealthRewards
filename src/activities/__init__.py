"""Shared Playwright selector helpers for Personify Health activities."""

from __future__ import annotations

import time
from typing import Union

from playwright.sync_api import Locator, Page

MODAL_SELECTORS = (
    "modal-container[role='dialog']:visible, "
    "[role='dialog'].modal.show:visible, "
    ".modal.show:visible, "
    "[role='alertdialog']:visible, "
    ".cdk-overlay-pane [role='dialog']:visible, "
    "#onetrust-accept-btn-handler:visible"
)

MODAL_CLOSE_SELECTORS = (
    "button:has-text('OK'):visible, "
    "button:has-text('Got it'):visible, "
    "button:has-text('Close'):visible, "
    "button:has-text('Done'):visible, "
    "button:has-text('Continue'):visible, "
    "button:has-text('Dismiss'):visible, "
    "button:has-text('No thanks'):visible, "
    "button:has-text('Skip'):visible, "
    "button[aria-label*='close' i]:visible, "
    "button.close:visible"
)


def dismiss_modals(page: Page) -> bool:
    """Close blocking modal dialogs or cookie banners. Returns True if any were dismissed."""
    dismissed = False
    for _ in range(3):
        try:
            modal = page.locator(MODAL_SELECTORS)
            if modal.count() == 0:
                break
            first = modal.first
            tag = ""
            try:
                tag = (first.get_attribute("id") or "").lower()
            except Exception:
                pass
            if tag == "onetrust-accept-btn-handler":
                first.click()
            else:
                btn = first.locator(MODAL_CLOSE_SELECTORS)
                if btn.count() > 0:
                    btn.first.click()
                else:
                    page.keyboard.press("Escape")
            dismissed = True
            time.sleep(0.5)
        except Exception:
            break
    return dismissed


def find_first_visible(scope: Union[Page, Locator], selectors: list[str]) -> Locator | None:
    """Return the first visible Locator matching any selector in the list."""
    for sel in selectors:
        try:
            loc = scope.locator(sel)
            count = loc.count()
            for idx in range(count):
                candidate = loc.nth(idx)
                if candidate.is_visible():
                    return candidate
        except Exception:
            continue
    return None


def click_first_visible(
    scope: Union[Page, Locator],
    selectors: list[str],
    dry_run: bool = False,
) -> str | None:
    """Click the first visible enabled element matching any selector. Returns matched selector or None."""
    page = scope if isinstance(scope, Page) else scope.page
    for sel in selectors:
        try:
            loc = scope.locator(sel)
            count = loc.count()
        except Exception as exc:
            first_line = str(exc).splitlines()[0] if str(exc) else repr(exc)
            print(f"[click] Selector '{sel}' lookup failed: {first_line}")
            continue
        for idx in range(count):
            candidate = loc.nth(idx)
            try:
                if not (candidate.is_visible() and candidate.is_enabled()):
                    continue
            except Exception:
                continue
            if dry_run:
                return sel
            try:
                candidate.scroll_into_view_if_needed()
                candidate.click()
                return sel
            except Exception as exc:
                first_line = str(exc).splitlines()[0] if str(exc) else repr(exc)
                print(f"[click] Selector '{sel}' failed: {first_line}")
                if dismiss_modals(page):
                    try:
                        candidate.scroll_into_view_if_needed()
                        candidate.click()
                        return sel
                    except Exception as retry_exc:
                        retry_line = str(retry_exc).splitlines()[0] if str(retry_exc) else repr(retry_exc)
                        print(f"[click] Selector '{sel}' retry failed: {retry_line}")
                break
    return None
