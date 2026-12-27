"""Healthy Habits / Trackers activity runner."""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

from playwright.sync_api import Locator, Page

from ..browser import human_pause
from ..config import AppConfig
from . import dismiss_modals


def _today_date_variants() -> list[str]:
    """Return lowercase date strings matching Personify Health past-tracking text."""
    now = datetime.now()
    mon = now.strftime("%b").lower()
    day_unpadded = str(now.day)
    day_padded = now.strftime("%d")
    year = now.year
    variants = [
        f"{mon} {day_unpadded}, {year}",
        f"{mon} {day_padded}, {year}",
        f"{mon} {day_unpadded}",
        f"{mon} {day_padded}",
    ]
    # Preserve order while deduplicating when day >= 10
    return list(dict.fromkeys(variants))


def _get_card_context_text(card: Locator) -> str:
    """Return lowercased inner text from the card's grandparent (or parent) container."""
    for xpath in ("xpath=../..", "xpath=.."):
        try:
            text = card.locator(xpath).inner_text().strip().lower()
            if text:
                return " ".join(text.split())
        except Exception:
            continue
    try:
        return " ".join(card.inner_text().strip().lower().split())
    except Exception:
        return ""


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
                cls_tokens = cls.split()
                if (
                    aria_pressed == "true"
                    or "is-selected" in cls
                    or "active" in cls_tokens
                    or "is-primary" in cls_tokens
                ):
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


def _wait_until_enabled(btn: Locator, timeout_sec: float = 3.0) -> bool:
    """Poll until a button becomes enabled after filling an input."""
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            if btn.is_visible() and btn.is_enabled():
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def _handle_sleep_tracker(card: Locator, rule: dict[str, Any], dry_run: bool) -> bool:
    hours_input = card.locator("#sleepHours")
    mins_input = card.locator("#sleepMinutes")
    submit_btn = card.locator("#track-sleep-cmx")
    if hours_input.count() == 0 or mins_input.count() == 0 or submit_btn.count() == 0:
        return False
    if not submit_btn.first.is_visible():
        return False

    hours_val = hours_input.first.input_value().strip()
    mins_val = mins_input.first.input_value().strip()
    existing_h = int(hours_val) if hours_val.isdigit() else 0
    existing_m = int(mins_val) if mins_val.isdigit() else 0
    existing_total = existing_h + (existing_m / 60.0)
    threshold = float(rule.get("min_threshold_hours", 7.0))

    if hours_val != "" and existing_total >= threshold:
        print(
            f"[trackers] Sleep already recorded ({existing_h}h {existing_m}m >= {threshold:g}h) -> skipping."
        )
        return False

    h = int(rule.get("hours", 9))
    m = int(rule.get("minutes", 0))
    if not dry_run:
        hours_input.first.fill(str(h))
        mins_input.first.fill(str(m))
        if not _wait_until_enabled(submit_btn.first):
            print("[trackers] Sleep submit button stayed disabled after filling.")
            return False
        submit_btn.first.click()
    print(f"[trackers] {'Would log' if dry_run else 'Logged'} Sleep -> {h}h {m}m (11pm-8am)")
    return True


def _is_mood_tracked_today(context_text: str, date_variants: list[str] | None = None) -> bool:
    """Return True if past mood history already includes an entry for today."""
    if not context_text:
        return False
    lowered = context_text.lower()
    variants = date_variants if date_variants is not None else _today_date_variants()
    return any(f"mood tracked on {d}" in lowered for d in variants)


def _handle_mood_tracker(card: Locator, rule: dict[str, Any], dry_run: bool) -> bool:
    if _is_mood_tracked_today(_get_card_context_text(card)):
        print("[trackers] Mood already tracked today -> skipping.")
        return False
    sel = str(rule.get("selector", "#mood-icon-button-5-id"))
    btn = card.locator(sel)
    if btn.count() == 0 or not btn.first.is_visible():
        return False
    if not dry_run:
        btn.first.scroll_into_view_if_needed()
        btn.first.click()
    print(f"[trackers] {'Would select' if dry_run else 'Selected'} Mood ({sel})")
    return True


def _extract_tracked_value_today(context_text: str, date_variants: list[str]) -> float | None:
    """Extract the highest/summed numeric value tracked today from past-tracking text."""
    # Prefer full-date variants first to avoid matching another year or partial text
    found_values: list[float] = []
    for date_str in date_variants:
        escaped = re.escape(date_str)
        # Pattern: "you tracked 60 minutes ... on dec 22" / "you tracked 60 on dec 22"
        pattern_before = rf"you tracked\s+(\d+(?:\.\d+)?)\b[^.\n]*?\bon\s+{escaped}\b"
        matches = re.findall(pattern_before, context_text)
        if not matches:
            # Fallback: "dec 22, 2026 ... 60 min"
            pattern_after = rf"\b{escaped}\b[^.\n]{{0,40}}?(\d+(?:\.\d+)?)\s*(?:min|minute|minutes|mins)\b"
            matches = re.findall(pattern_after, context_text)
        if matches:
            for m in matches:
                try:
                    found_values.append(float(m))
                except ValueError:
                    continue
            if found_values:
                return max(found_values)
    return None


def _extract_chart_value_today(card: Locator, date_variants: list[str], wait_sec: float = 8.0) -> float | None:
    """Read today's numeric value from a horizontal SVG bar chart (e.g. Mindful Moment)."""
    try:
        card.scroll_into_view_if_needed()
    except Exception:
        pass
    # Wait briefly if the chart is still showing its loading placeholder ("L")
    deadline = time.time() + wait_sec
    while time.time() < deadline:
        try:
            has_chart = card.evaluate(
                """(c, dates) => {
                    const gp = c.parentElement?.parentElement || c.parentElement || c;
                    const svg = gp.querySelector("svg");
                    if (!svg) return false;
                    const texts = Array.from(svg.querySelectorAll("text")).map(t => (t.textContent || "").trim().toLowerCase());
                    return texts.some(t => dates.includes(t));
                }""",
                date_variants,
            )
            if has_chart:
                break
        except Exception:
            break
        time.sleep(0.4)

    try:
        val = card.evaluate(
            """(c, dates) => {
                const gp = c.parentElement?.parentElement || c.parentElement || c;
                const svg = gp.querySelector("svg");
                if (!svg) return null;
                const items = Array.from(svg.querySelectorAll("text")).map(t => {
                    const r = t.getBoundingClientRect();
                    return {
                        text: (t.textContent || "").trim().replace(/\\s+/g, " ").toLowerCase(),
                        cy: r.y + r.height / 2,
                        h: r.height,
                        w: r.width
                    };
                }).filter(x => x.w > 0 && x.h > 0);
                const todayTick = items.find(x => dates.includes(x.text));
                if (!todayTick) return null;
                let maxVal = null;
                for (const item of items) {
                    if (Math.abs(item.cy - todayTick.cy) > 14) continue;
                    const m = item.text.match(/^(\\d+(?:\\.\\d+)?)\\s*(?:min|minute|minutes|mins)$/);
                    if (m) {
                        const n = parseFloat(m[1]);
                        if (maxVal === null || n > maxVal) maxVal = n;
                    }
                }
                return maxVal;
            }""",
            date_variants,
        )
        return float(val) if val is not None else None
    except Exception:
        return None


def _handle_number_tracker(card: Locator, rule: dict[str, Any], dry_run: bool) -> bool:
    in_sel = str(rule.get("input_selector", ""))
    sub_sel = str(rule.get("submit_selector", ""))
    val = str(rule.get("value", ""))
    label = str(rule.get("match", ""))
    if not in_sel or not sub_sel or not val:
        return False

    inp = card.locator(in_sel)
    sub = card.locator(sub_sel)
    if inp.count() == 0 or sub.count() == 0 or not inp.first.is_visible() or not sub.first.is_visible():
        return False

    date_variants = _today_date_variants()
    context_text = _get_card_context_text(card)
    is_steps = "step" in label.lower()

    if is_steps:
        # Preserve AppleHealth vs manual distinction: AppleHealth may sync partial steps
        # while the user still wants the configured manual step target logged.
        if any(f"you tracked {val} steps manually on {d}" in context_text for d in date_variants):
            print(f"[trackers] '{label}' already tracked {val} manually today -> skipping.")
            return False
    else:
        min_raw = rule.get("min_value")
        try:
            min_threshold = float(min_raw) if min_raw is not None else float(val)
        except (TypeError, ValueError):
            min_threshold = None

        existing_val = _extract_tracked_value_today(context_text, date_variants)
        if existing_val is None:
            existing_val = _extract_chart_value_today(card, date_variants)
        if existing_val is not None and min_threshold is not None and existing_val >= min_threshold:
            print(
                f"[trackers] '{label}' already tracked ({existing_val:g} >= {min_threshold:g}) today -> skipping."
            )
            return False

    if not dry_run:
        inp.first.scroll_into_view_if_needed()
        inp.first.fill(val)
        if not _wait_until_enabled(sub.first):
            print(f"[trackers] Submit button '{sub_sel}' stayed disabled after filling '{val}'.")
            return False
        sub.first.click()
    print(f"[trackers] {'Would log' if dry_run else 'Logged'} '{label}' -> {val}")
    return True


def _is_workout_tracked_today(context_text: str) -> bool:
    """Return True if past workout data already shows an entry for today."""
    if not context_text:
        return False
    now = datetime.now()
    mon = now.strftime("%b").lower()
    year = now.year
    full_dates = list(dict.fromkeys([f"{mon} {now.day}, {year}", f"{mon} {now.strftime('%d')}, {year}"]))
    short_dates = list(dict.fromkeys([f"{mon} {now.day}", f"{mon} {now.strftime('%d')}"]))

    if any(f"you tracked nothing on {d}" in context_text for d in full_dates + short_dates):
        return False

    # Look inside the "past workout data" section so header labels don't cause false positives
    marker_idx = context_text.find("past workout data")
    section_text = context_text[marker_idx:] if marker_idx != -1 else context_text
    for d in full_dates:
        if re.search(rf"\b{re.escape(d)}\b", section_text):
            return True
    for d in short_dates:
        if re.search(rf"you tracked\s+(?!nothing\b)\S+[^.\n]*?\bon\s+{re.escape(d)}\b", section_text):
            return True
    return False


def _handle_workout_tracker(card: Locator, rule: dict[str, Any], dry_run: bool) -> bool:
    activity = str(rule.get("activity", "Yoga")).strip()
    minutes = int(rule.get("minutes", 45))
    act_sel = str(rule.get("activity_input_selector", "#v-control--input"))
    dur_sel = str(rule.get("duration_input_selector", "#steps-converter-time-input"))
    sub_sel = str(rule.get("submit_selector", "#steps-converter-submit-cmx"))

    act_input = card.locator(act_sel)
    if act_input.count() == 0 or not act_input.first.is_visible():
        return False

    context_text = _get_card_context_text(card)
    if _is_workout_tracked_today(context_text):
        print(f"[trackers] Workout already tracked today -> skipping '{activity}' {minutes}m.")
        return False

    if dry_run:
        print(f"[trackers] Would log workout '{activity}' -> {minutes}m")
        return True

    page = card.page
    act_input.first.scroll_into_view_if_needed()
    act_input.first.click()
    act_input.first.fill(activity)
    time.sleep(0.8)

    options = page.locator("[role='option']")
    chosen = None
    fallback = None
    target_lower = activity.lower()
    deadline = time.time() + 5.0
    while time.time() < deadline and chosen is None:
        try:
            count = options.count()
            for idx in range(count):
                opt = options.nth(idx)
                if not opt.is_visible():
                    continue
                opt_text = opt.inner_text().strip().lower()
                if opt_text == target_lower:
                    chosen = opt
                    break
                if fallback is None and target_lower in opt_text:
                    fallback = opt
        except Exception:
            pass
        if chosen is None:
            time.sleep(0.2)

    target_opt = chosen or fallback
    if target_opt is None:
        print(f"[trackers] Could not find workout dropdown option matching '{activity}'.")
        return False

    target_opt.scroll_into_view_if_needed()
    target_opt.click()

    dur_input = card.locator(dur_sel)
    try:
        dur_input.first.wait_for(state="visible", timeout=5000)
    except Exception:
        print(f"[trackers] Duration input '{dur_sel}' did not become visible after selecting '{activity}'.")
        return False

    dur_input.first.fill(str(minutes))
    sub_btn = card.locator(sub_sel)
    if sub_btn.count() == 0 or not _wait_until_enabled(sub_btn.first, timeout_sec=5.0):
        print(f"[trackers] Workout submit button '{sub_sel}' stayed disabled after filling {minutes}m.")
        return False

    sub_btn.first.click()
    print(f"[trackers] Logged workout '{activity}' -> {minutes}m")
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
            if not dry_run:
                dismiss_modals(page)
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

                if not rule.get("enabled", True):
                    print(f"[trackers] '{rule.get('match')}' disabled -> skipping.")
                    matched_rules.add(rule_idx)
                    break

                if action == "skip":
                    matched_rules.add(rule_idx)
                    break

                did_act = False
                if action == "sleep":
                    did_act = _handle_sleep_tracker(card, rule, dry_run)
                elif action == "mood":
                    did_act = _handle_mood_tracker(card, rule, dry_run)
                elif action == "number":
                    did_act = _handle_number_tracker(card, rule, dry_run)
                elif action == "workout":
                    did_act = _handle_workout_tracker(card, rule, dry_run)
                else:
                    btn_selectors = yes_selectors if action == "yes" else no_selectors
                    if _click_unpressed_button(card, btn_selectors, dry_run=dry_run):
                        did_act = True
                        print(
                            f"[trackers] {'Would mark' if dry_run else 'Marked'} "
                            f"'{rule.get('match')}' -> {action.upper()}"
                        )

                matched_rules.add(rule_idx)
                if did_act:
                    completed += 1
                    if not dry_run:
                        human_pause(cfg, multiplier=0.8)
                        dismiss_modals(page)
                # Each tracker card must only ever match one rule
                break

    return {"completed": completed, "skipped": 0}
