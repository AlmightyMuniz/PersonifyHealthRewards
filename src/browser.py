"""Playwright persistent browser context, login flow, and portal discovery."""

from __future__ import annotations

import random
import time
from contextlib import contextmanager
from typing import Iterator
from urllib.parse import urlparse

from playwright.sync_api import BrowserContext, Page, sync_playwright

from .config import AppConfig


def human_pause(cfg: AppConfig, multiplier: float = 1.0) -> None:
    """Sleep for a randomized human-like duration."""
    timing = cfg.timing
    low = float(timing.get("min_delay_sec", 1.2)) * multiplier
    high = float(timing.get("max_delay_sec", 3.5)) * multiplier
    time.sleep(random.uniform(low, max(low, high)))


@contextmanager
def open_persistent_context(cfg: AppConfig, headless: bool = True) -> Iterator[BrowserContext]:
    """Open a persistent Chromium context backed by cfg.profile_dir."""
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(cfg.profile_dir),
            headless=headless,
            viewport={"width": 1280, "height": 860},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        timeout_ms = int(cfg.timing.get("action_timeout_ms", 10000))
        nav_timeout_ms = int(cfg.timing.get("page_load_timeout_ms", 30000))
        context.set_default_timeout(timeout_ms)
        context.set_default_navigation_timeout(nav_timeout_ms)
        try:
            yield context
        finally:
            context.close()


def get_or_create_page(context: BrowserContext) -> Page:
    """Return the first open page or create a new one."""
    return context.pages[0] if context.pages else context.new_page()


def is_login_required(page: Page, cfg: AppConfig) -> bool:
    """Detect whether the current page is showing a login / SSO gate."""
    parsed = urlparse(page.url.lower())
    if not parsed.netloc or not parsed.netloc.endswith("app.personifyhealth.com"):
        return True

    target = f"{parsed.netloc}{parsed.path}"
    indicators = [s.lower() for s in cfg.portal.get("login_url_indicators", [])]
    if any(ind in target for ind in indicators):
        return True

    # Also check for visible password fields as a fallback signal
    try:
        if page.locator("input[type='password']:visible").count() > 0:
            return True
    except Exception:
        pass
    return False


def _is_authenticated_dashboard(page: Page, cfg: AppConfig) -> bool:
    """Return True only once the authenticated portal UI is visibly rendered."""
    if is_login_required(page, cfg):
        return False
    try:
        parsed = urlparse(page.url.lower())
        if parsed.fragment.startswith("/"):
            return True
        return (
            page.locator(
                "#MenuItemHome:visible, genesis-frontend-board-card:visible, "
                "#pal-view-all-button:visible, [id^='MenuItem']:visible"
            ).count()
            > 0
        )
    except Exception:
        return False


def interactive_login(cfg: AppConfig, timeout_sec: int = 600) -> bool:
    """Launch a headed browser for the user to complete SSO/2FA login and persist cookies."""
    base_url = cfg.portal.get("base_url", "https://app.personifyhealth.com")
    print(f"[login] Opening {base_url} in headed mode...")
    print("[login] Complete your sign-in in the browser window. Waiting up to 10 minutes...")

    with open_persistent_context(cfg, headless=False) as context:
        page = get_or_create_page(context)
        page.goto(base_url, wait_until="domcontentloaded")
        # Let any immediate client-side OIDC redirect settle before polling
        time.sleep(3.0)

        last_logged_url = ""
        last_log_time = 0.0
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            time.sleep(2.0)
            try:
                if page.is_closed():
                    print("[login] Browser window closed before login completed.")
                    return False

                current_url = page.url
                now = time.time()
                if current_url != last_logged_url or (now - last_log_time) >= 20.0:
                    print(f"[login] Current URL: {current_url}")
                    last_logged_url = current_url
                    last_log_time = now

                if _is_authenticated_dashboard(page, cfg):
                    print(f"[login] Authenticated session detected at {page.url}")
                    print("[login] Waiting 5s for cookies/storage to settle before saving...")
                    time.sleep(5.0)
                    if _is_authenticated_dashboard(page, cfg):
                        return True
            except Exception:
                print("[login] Browser window closed before login completed.")
                return False

        print("[login] Timed out waiting for login completion.")
        return False


def discover_portal(cfg: AppConfig, headless: bool = True) -> None:
    """Navigate key pages and print visible cards, buttons, and test IDs for config tuning."""
    urls = [
        ("Home", cfg.portal.get("home_url", "https://app.personifyhealth.com/#/home")),
        ("Trackers", cfg.activities.get("trackers", {}).get("url", "https://app.personifyhealth.com/#/healthyhabits")),
        ("Journeys", cfg.activities.get("journeys", {}).get("url", "https://app.personifyhealth.com/#/journeys")),
    ]

    with open_persistent_context(cfg, headless=headless) as context:
        page = get_or_create_page(context)
        for label, url in urls:
            print(f"\n=== DISCOVER: {label} ({url}) ===")
            page.goto(url, wait_until="domcontentloaded")
            human_pause(cfg, multiplier=1.5)

            if is_login_required(page, cfg):
                print("[discover] Session is not logged in! Run with --login first.")
                return

            snapshot_path = cfg.screenshot_dir / f"discover_{label.lower()}.png"
            page.screenshot(path=str(snapshot_path), full_page=True)
            print(f"[discover] Saved screenshot: {snapshot_path}")

            items = page.evaluate(
                """() => {
                    const results = [];
                    const seen = new Set();
                    document.querySelectorAll('h1, h2, h3, h4, button, [role="button"], [data-testid]').forEach(el => {
                        const rect = el.getBoundingClientRect();
                        if (rect.width === 0 || rect.height === 0) return;
                        const text = (el.innerText || el.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
                        const tid = el.getAttribute('data-testid') || '';
                        const tag = el.tagName.toLowerCase();
                        const key = `${tag}|${tid}|${text}`;
                        if (!seen.has(key) && (text || tid)) {
                            seen.add(key);
                            results.push({ tag, tid, text });
                        }
                    });
                    return results.slice(0, 80);
                }"""
            )
            for item in items:
                tid_part = f" [data-testid={item['tid']}]" if item["tid"] else ""
                print(f"  <{item['tag']}>{tid_part}: {item['text']}")
