"""Shared Playwright selector helpers for Personify Health activities."""

from __future__ import annotations

from typing import Union

from playwright.sync_api import Locator, Page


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
    for sel in selectors:
        try:
            loc = scope.locator(sel)
            count = loc.count()
            for idx in range(count):
                candidate = loc.nth(idx)
                if candidate.is_visible() and candidate.is_enabled():
                    if not dry_run:
                        candidate.scroll_into_view_if_needed()
                        candidate.click()
                    return sel
        except Exception:
            continue
    return None
