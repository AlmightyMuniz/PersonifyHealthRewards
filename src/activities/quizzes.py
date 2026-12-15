"""Daily/Weekly Quizzes & Trivia activity runner."""

from __future__ import annotations

from playwright.sync_api import Page

from ..browser import human_pause
from ..config import AppConfig
from . import click_first_visible, find_first_visible


def run_quizzes(page: Page, cfg: AppConfig, dry_run: bool = False) -> dict[str, int]:
    """Complete any visible Daily/Weekly Quiz or Trivia card."""
    section = cfg.activities.get("quizzes", {})
    if not section.get("enabled", True):
        return {"completed": 0, "skipped": 1}

    url = section.get("url", cfg.portal.get("home_url", "https://app.personifyhealth.com/#/home"))
    container_selectors = section.get("container_selectors", [])
    option_selectors = section.get("option_selectors", [])
    submit_selectors = section.get("submit_selectors", [])

    if page.url != url:
        page.goto(url, wait_until="domcontentloaded")
        human_pause(cfg)

    container = find_first_visible(page, container_selectors)
    if container is None:
        return {"completed": 0, "skipped": 0}

    completed = 0
    if click_first_visible(container, option_selectors, dry_run=dry_run):
        if not dry_run:
            human_pause(cfg, multiplier=0.7)
        if click_first_visible(container, submit_selectors, dry_run=dry_run):
            completed += 1
            print(f"[quizzes] {'Would submit' if dry_run else 'Submitted'} quiz answer")
            if not dry_run:
                human_pause(cfg)

    return {"completed": completed, "skipped": 0}
