"""Healthy Habits / Trackers activity runner."""

from __future__ import annotations

import random
from typing import Any

from playwright.sync_api import Locator, Page

from ..browser import human_pause
from ..config import AppConfig


def _click_unpressed_button(card: Locator, selectors: list[str], dry_run: bool) -> bool:
    """Click the first visible, enabled, not-already-selected button matching selectors."""
    for sel in selectors:
        try:
            loc = card.locator(sel)
            for idx in range(loc.count()):
                candidate = loc.nth(idx)
                if not candidate.is_visible() or not candidate.is_enabled():
                    continue
                aria_pressed = (candidate.get_attribute("aria-pressed") or "").lower()
                cls = (candidate.get_attribute("class") or "").lower()
                if aria_pressed == "true" or "is-selected" in cls or "active" in cls.split():
                    return False
                if not dry_run:
                    candidate.scroll_into_view_if_needed()
                    candidate.click()
                return True
        except Exception:
            continue
    return False


def _build_card_haystack(card: Locator) -> str:
    """Combine card id, inner text, and parent text for resilient tracker title matching."""
    parts: list[str] = []
    try:
        cid = (card.get_attribute("id") or "").replace("-", " ").lower()
        if cid:
            parts.append(cid)
    except Exception:
        pass
    try:
        parts.append(card.inner_text().strip().lower())
    except Exception:
        pass
    try:
        parts.append(card.locator("xpath=..").inner_text().strip().lower())
    except Exception:
        pass
    return " ".join(parts)


def _handle_sleep_tracker(card: Locator, rule: dict[str, Any], dry_run: bool) -> bool:
    hours_input = card.locator("#sleepHours")
    mins_input = card.locator("#sleepMinutes")
    submit_btn = card.locator("#track-sleep-cmx")
    if hours_input.count() == 0 or mins_input.count() == 0 or submit_btn.count() == 0:
        return False
    if not submit_btn.first.is_visible() or not submit_btn.first.is_enabled():
        return False

    h = random.randint(int(rule.get("min_hours", 7)), int(rule.get("max_hours", 8)))
    m = random.randint(int(rule.get("min_minutes", 30)), int(rule.get("max_minutes", 55)))
    if not dry_run:
        hours_input.first.fill(str(h))
        mins_input.first.fill(str(m))
        submit_btn.first.click()
    print(f"[trackers] {'Would log' if dry_run else 'Logged'} Sleep -> {h}h {m}m")
    return True


def _handle_mood_tracker(card: Locator, rule: dict[str, Any], dry_run: bool) -> bool:
    sel = str(rule.get("selector", "#mood-icon-button-5-id"))
    btn = card.locator(sel)
    if btn.count() == 0 or not btn.first.is_visible():
        return False
    if not dry_run:
        btn.first.scroll_into_view_if_needed()
        btn.first.click()
    print(f"[trackers] {'Would select' if dry_run else 'Selected'} Mood ({sel})")
    return True


def _handle_number_tracker(card: Locator, rule: dict[str, Any], dry_run: bool) -> bool:
    in_sel = str(rule.get("input_selector", ""))
    sub_sel = str(rule.get("submit_selector", ""))
    val = str(rule.get("value", ""))
    if not in_sel or not sub_sel or not val:
        return False
    inp = card.locator(in_sel)
    sub = card.locator(sub_sel)
    if inp.count() == 0 or sub.count() == 0 or not sub.first.is_visible() or not sub.first.is_enabled():
        return False
    if not dry_run:
        inp.first.fill(val)
        sub.first.click()
    print(f"[trackers] {'Would log' if dry_run else 'Logged'} '{rule.get('match')}' -> {val}")
    return True


def run_trackers(page: Page, cfg: AppConfig, dry_run: bool = False) -> dict[str, int]:
    """Complete configured Healthy Habits / Trackers."""
    section = cfg.activities.get("trackers", {})
    if not section.get("enabled", True):
        return {"completed": 0, "skipped": 1}

    url = section.get("url", "https://app.personifyhealth.com/#/healthyhabits")
    rules = section.get("rules", [])
    card_selectors = section.get("card_selectors", ["[id$='-input-container']"])
    yes_selectors = section.get("yes_button_selectors", ["[id$='-track-yes']", "button:has-text('Yes')"])
    no_selectors = section.get("no_button_selectors", ["[id$='-track-no']", "button:has-text('No')"])

    if not rules:
        print("[trackers] No tracker rules configured in config.yaml.")
        return {"completed": 0, "skipped": 0}

    page.goto(url, wait_until="domcontentloaded")
    try:
        page.wait_for_selector("[id$='-input-container']", timeout=15000)
    except Exception:
        print("[trackers] Timed out waiting for tracker containers.")
        return {"completed": 0, "skipped": 0}
    human_pause(cfg, multiplier=1.0)

    completed = 0
    matched_rules: set[int] = set()

    for card_sel in card_selectors:
        cards = page.locator(card_sel)
        try:
            card_count = cards.count()
        except Exception:
            continue

        for idx in range(card_count):
            card = cards.nth(idx)
            try:
                if not card.is_visible():
                    continue
                haystack = _build_card_haystack(card)
            except Exception:
                continue

            for rule_idx, rule in enumerate(rules):
                if rule_idx in matched_rules:
                    continue
                needle = str(rule.get("match", "")).strip().lower()
                action = str(rule.get("action", "yes")).strip().lower()
                if not needle or needle not in haystack:
                    continue

                if action == "skip":
                    matched_rules.add(rule_idx)
                    continue

                did_act = False
                if action == "sleep":
                    did_act = _handle_sleep_tracker(card, rule, dry_run)
                elif action == "mood":
                    did_act = _handle_mood_tracker(card, rule, dry_run)
                elif action == "number":
                    did_act = _handle_number_tracker(card, rule, dry_run)
                else:
                    btn_selectors = yes_selectors if action == "yes" else no_selectors
                    if _click_unpressed_button(card, btn_selectors, dry_run=dry_run):
                        did_act = True
                        print(
                            f"[trackers] {'Would mark' if dry_run else 'Marked'} "
                            f"'{rule.get('match')}' -> {action.upper()}"
                        )

                if did_act:
                    matched_rules.add(rule_idx)
                    completed += 1
                    if not dry_run:
                        human_pause(cfg, multiplier=0.8)

    return {"completed": completed, "skipped": 0}
