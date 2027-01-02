"""Unit tests for config merging, tracker idempotency, rewards parsing, and runner helpers."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from pathlib import Path

# Allow running unit tests on machines without Playwright installed (Docker uses the real package)
try:
    import playwright.sync_api  # noqa: F401
except ImportError:
    _pw = types.ModuleType("playwright")
    _pw_sync = types.ModuleType("playwright.sync_api")
    _pw_sync.BrowserContext = object  # type: ignore[attr-defined]
    _pw_sync.Locator = object  # type: ignore[attr-defined]
    _pw_sync.Page = object  # type: ignore[attr-defined]
    _pw_sync.sync_playwright = lambda: None  # type: ignore[attr-defined]
    sys.modules.setdefault("playwright", _pw)
    sys.modules.setdefault("playwright.sync_api", _pw_sync)

from src.activities.daily_cards import _wait_for_board_cards
from src.activities.rewards import (
    format_milestone_text,
    parse_earnings_history_today,
    parse_home_points_text,
    parse_rewards_page_meta,
)
from src.activities.trackers import (
    _extract_tracked_value_today,
    _is_mood_tracked_today,
    _is_workout_tracked_today,
    _today_date_variants,
)
import yaml

from src.config import AppConfig, merge_config
from src.manual_assist import _AssistState, _make_handler, build_assist_url
from src.runner import _daily_cards_zero_warning, _format_rewards_fields, _prune_old_screenshots, _trim_log_file


class TestConfigMerge(unittest.TestCase):
    def test_merges_tracker_rules_and_preserves_overrides(self) -> None:
        defaults = {
            "portal": {"home_url": "https://app.personifyhealth.com/#/home", "login_url_indicators": ["login", "sso"]},
            "activities": {
                "daily_cards": {"complete_button_selectors": ["#a", "#b", "#c"]},
                "trackers": {
                    "rules": [
                        {"match": "Mindful Moment", "action": "number", "value": "60", "min_value": 60},
                        {"match": "Mindful Minute", "action": "yes"},
                        {"match": "Better Boundaries", "action": "yes"},
                    ]
                },
                "journeys": {
                    "active_journey_selectors": [".container:has(#my-journeys-title) a.journey-tile"],
                    "start_journey_selectors": ["#start-journey-button", "button:has-text('Start')"],
                },
            },
        }
        override = {
            "portal": {"login_url_indicators": ["login", "custom-idp"]},
            "activities": {
                "daily_cards": {"complete_button_selectors": ["#a", "#x"]},
                "trackers": {
                    "rules": [
                        {"match": "Mindful Moment", "action": "number", "value": "90"},
                        {"match": "Mindful Minute", "action": "skip"},
                        {"match": "Custom Habit", "action": "no"},
                    ]
                },
                "journeys": {
                    "active_journey_selectors": ["a.journey-tile"],
                },
            },
        }
        merged = merge_config(defaults, override)

        self.assertEqual(merged["portal"]["login_url_indicators"], ["login", "custom-idp", "sso"])
        self.assertEqual(merged["activities"]["daily_cards"]["complete_button_selectors"], ["#a", "#x", "#b", "#c"])
        self.assertEqual(
            merged["activities"]["journeys"]["active_journey_selectors"],
            [".container:has(#my-journeys-title) a.journey-tile"],
        )
        rules = merged["activities"]["trackers"]["rules"]
        self.assertEqual([r["match"] for r in rules], ["Mindful Moment", "Mindful Minute", "Better Boundaries", "Custom Habit"])
        self.assertEqual(rules[0]["value"], "90")
        self.assertEqual(rules[0]["min_value"], 60)
        self.assertEqual(rules[1]["action"], "skip")
        self.assertEqual(rules[2]["action"], "yes")
        self.assertEqual(rules[3]["action"], "no")

    def test_respects_custom_active_journey_selector(self) -> None:
        defaults = {"activities": {"journeys": {"active_journey_selectors": [".default"]}}}
        override = {"activities": {"journeys": {"active_journey_selectors": [".custom-active"]}}}
        merged = merge_config(defaults, override)
        self.assertEqual(merged["activities"]["journeys"]["active_journey_selectors"], [".custom-active"])

    def test_tracker_enabled_flag_merge(self) -> None:
        defaults = {
            "activities": {
                "trackers": {
                    "rules": [
                        {
                            "match": "Get Some Sleep",
                            "enabled": False,
                            "action": "sleep",
                            "min_threshold_hours": 7,
                            "hours": 9,
                            "minutes": 0,
                        }
                    ]
                }
            }
        }
        legacy_override = {
            "activities": {
                "trackers": {
                    "rules": [
                        {
                            "match": "Get Some Sleep",
                            "action": "sleep",
                            "min_threshold_hours": 7,
                            "hours": 9,
                            "minutes": 0,
                        }
                    ]
                }
            }
        }
        explicit_enable_override = {
            "activities": {
                "trackers": {
                    "rules": [
                        {
                            "match": "Get Some Sleep",
                            "enabled": True,
                            "action": "sleep",
                        }
                    ]
                }
            }
        }
        merged_legacy = merge_config(defaults, legacy_override)
        self.assertFalse(merged_legacy["activities"]["trackers"]["rules"][0]["enabled"])

        merged_enabled = merge_config(defaults, explicit_enable_override)
        self.assertTrue(merged_enabled["activities"]["trackers"]["rules"][0]["enabled"])

    def test_default_config_disables_sleep_tracker(self) -> None:
        cfg_path = Path(__file__).resolve().parent.parent / "config.example.yaml"
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        rules = data["activities"]["trackers"]["rules"]
        sleep_rule = next(r for r in rules if r.get("match") == "Get Some Sleep")
        self.assertIs(sleep_rule.get("enabled"), False)


class TestTrackerHelpers(unittest.TestCase):
    def test_today_date_variants_contains_expected(self) -> None:
        variants = _today_date_variants()
        now = datetime.now()
        self.assertIn(f"{now.strftime('%b').lower()} {now.day}", variants)
        self.assertIn(f"{now.strftime('%b').lower()} {now.day}, {now.year}", variants)

    def test_extract_tracked_value_today(self) -> None:
        variants = ["dec 22, 2026", "dec 22"]
        txt = "past tracking you tracked 60 minutes on dec 22, 2026"
        self.assertEqual(_extract_tracked_value_today(txt, variants), 60.0)
        self.assertIsNone(_extract_tracked_value_today("you tracked 45 minutes on dec 21, 2026", variants))

    def test_is_mood_tracked_today(self) -> None:
        variants = ["dec 22, 2026", "dec 22"]
        self.assertTrue(_is_mood_tracked_today("mood tracked on Dec 22, 2026 was Happy", variants))
        self.assertFalse(_is_mood_tracked_today("mood tracked on Dec 21, 2026 was Happy", variants))

    def test_is_workout_tracked_today(self) -> None:
        now = datetime.now()
        today_full = f"{now.strftime('%b')} {now.day}, {now.year}"
        untracked = f"Past workout data. you tracked nothing on {today_full} 12:00 AM"
        tracked = f"Past workout data. you tracked 45 minutes for Yoga on {today_full} 12:00 AM"
        self.assertFalse(_is_workout_tracked_today(untracked.lower()))
        self.assertTrue(_is_workout_tracked_today(tracked.lower()))


class TestRewardsParsers(unittest.TestCase):
    def test_parse_home_points_text(self) -> None:
        self.assertEqual(parse_home_points_text("15,590 / 20,000"), {"total_points": 15590, "target_points": 20000})
        self.assertEqual(parse_home_points_text("3,200 Points"), {"total_points": 3200, "target_points": None})
        self.assertEqual(parse_home_points_text(""), {"total_points": None, "target_points": None})

    def test_parse_rewards_page_meta_live_sample(self) -> None:
        sample = (
            "10 days left to earn rewards You have 15,590 Points "
            "Level 1:Done! 1,000Points $10 Rewards Cash "
            "Level 2:Done! 5,000Points $15 Rewards Cash "
            "Level 3:Done! 12,000Points $20 Rewards Cash "
            "Level 4:Almost There! 20,000Points $30 Rewards Cash 4,410 Points to go!"
        )
        meta = parse_rewards_page_meta(sample)
        self.assertEqual(meta["days_left"], 10)
        self.assertEqual(meta["next_level"], "Level 4")
        self.assertEqual(meta["target_points"], 20000)
        self.assertEqual(meta["next_reward_cash"], "$30")
        self.assertEqual(meta["points_to_next"], 4410)
        self.assertEqual(meta["current_level"], 3)

    def test_parse_earnings_history_today(self) -> None:
        now = datetime(2026, 12, 22, 10, 0, 0)
        sample = "MY POINTS FOR DECEMBER 2026 POINTS Total Points 6,870 DEC 22 Total Points 240 Track sleep 10 Points DEC 21 Total Points 610"
        self.assertEqual(parse_earnings_history_today(sample, now=now), 240)
        self.assertEqual(parse_earnings_history_today("MY POINTS FOR DECEMBER 2026 DEC 21 Total Points 610", now=now), 0)
        self.assertIsNone(parse_earnings_history_today("Loading...", now=now))

    def test_format_milestone_text(self) -> None:
        text = format_milestone_text(
            {"points_to_next": 4410, "next_level": "Level 4", "next_reward_cash": "$30", "days_left": 10}
        )
        self.assertEqual(text, "4,410 pts to Level 4 ($30) • 10d left")
        self.assertEqual(format_milestone_text({"days_left": 3}), "3d left")
        self.assertEqual(format_milestone_text({}), "")


class TestRunnerHelpers(unittest.TestCase):
    def test_format_rewards_fields(self) -> None:
        fields = _format_rewards_fields(
            {
                "today_points": 240,
                "total_points": 15590,
                "target_points": 20000,
                "rewards_cash": "$45",
                "points_to_next": 4410,
                "next_level": "Level 4",
                "next_reward_cash": "$30",
                "days_left": 10,
            }
        )
        self.assertEqual(len(fields), 3)
        self.assertEqual(fields[0]["name"], "Today's Reward Points")
        self.assertEqual(fields[0]["value"], "240 pts")
        self.assertEqual(fields[1]["name"], "Total Reward Points")
        self.assertEqual(fields[1]["value"], "15,590 / 20,000 pts ($45 cash)")
        self.assertEqual(fields[2]["name"], "Next Milestone")
        self.assertEqual(fields[2]["value"], "4,410 pts to Level 4 ($30) • 10d left")
        self.assertEqual(_format_rewards_fields(None), [])

    def test_prune_old_screenshots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            old_file = d / "old.png"
            new_file = d / "new.png"
            old_file.write_bytes(b"old")
            new_file.write_bytes(b"new")
            ancient = time.time() - (20 * 86400)
            os.utime(old_file, (ancient, ancient))
            removed = _prune_old_screenshots(d, max_age_days=14)
            self.assertEqual(removed, 1)
            self.assertFalse(old_file.exists())
            self.assertTrue(new_file.exists())

    def test_daily_cards_zero_warning_distinguishes_timeout(self) -> None:
        self.assertIn("timed out", _daily_cards_zero_warning(True).lower())
        self.assertIn("selector change", _daily_cards_zero_warning(False).lower())

    def test_wait_for_board_cards_reloads_once_on_timeout(self) -> None:
        class FakePage:
            def __init__(self, fail_attempts: int) -> None:
                self.fail_attempts = fail_attempts
                self.waits = 0
                self.reloads = 0

            def wait_for_selector(self, selector: str, timeout: int = 0) -> None:
                self.waits += 1
                if self.waits <= self.fail_attempts:
                    raise TimeoutError("timed out")

            def reload(self, wait_until: str = "domcontentloaded") -> None:
                self.reloads += 1

        page_recovers = FakePage(fail_attempts=1)
        self.assertTrue(_wait_for_board_cards(page_recovers, timeout_ms=1000))  # type: ignore[arg-type]
        self.assertEqual(page_recovers.waits, 2)
        self.assertEqual(page_recovers.reloads, 1)

        page_stays_stuck = FakePage(fail_attempts=2)
        self.assertFalse(_wait_for_board_cards(page_stays_stuck, timeout_ms=1000))  # type: ignore[arg-type]
        self.assertEqual(page_stays_stuck.waits, 2)
        self.assertEqual(page_stays_stuck.reloads, 1)

    def test_trim_log_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "background_log.txt"
            log_path.write_text("\n".join(f"line {i}" for i in range(50)) + "\n", encoding="utf-8")
            trimmed = _trim_log_file(log_path, max_bytes=100, keep_lines=10)
            self.assertTrue(trimmed)
            lines = log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 10)
            self.assertEqual(lines[-1], "line 49")


class TestManualAssist(unittest.TestCase):
    def test_build_assist_url_strips_trailing_slash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            cfg = AppConfig(
                data_dir=d,
                profile_dir=d,
                screenshot_dir=d,
                state_file=d / "state.json",
                config_path=d / "config.yaml",
                discord_webhook_url="",
                schedule_window_start="",
                schedule_jitter_minutes=15,
                novnc_public_url="http://192.168.1.2:6080/",
            )
            self.assertEqual(build_assist_url(cfg), "http://192.168.1.2:6080")

    def test_assist_state_accepts_first_action_only(self) -> None:
        st = _AssistState(title="Err", detail="boom", deadline=time.monotonic() + 60, allow_skip=True)
        self.assertTrue(st.set_action("retry"))
        self.assertFalse(st.set_action("abort"))
        self.assertEqual(st.action, "retry")
        st.finish("retry")
        snap = st.snapshot()
        self.assertFalse(snap["active"])
        self.assertEqual(snap["result"], "retry")

    def test_assist_http_endpoints(self) -> None:
        import json
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer

        with tempfile.TemporaryDirectory() as tmp:
            st = _AssistState(title="Step Failed", detail="Timeout", deadline=time.monotonic() + 60, allow_skip=False)
            handler_cls = _make_handler(st, Path(tmp), ws_port=6081)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                html = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode("utf-8")
                self.assertIn("Retry &amp; Resume", html)

                status = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5).read())
                self.assertTrue(status["active"])
                self.assertFalse(status["allow_skip"])

                # skip disallowed when allow_skip=False
                req_skip = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps({"action": "skip"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_skip, timeout=5)
                self.assertEqual(ctx.exception.code, 400)

                # retry allowed
                req_retry = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps({"action": "retry"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                resp = json.loads(urllib.request.urlopen(req_retry, timeout=5).read())
                self.assertTrue(resp["ok"])
                self.assertEqual(st.action, "retry")
            finally:
                server.shutdown()
                server.server_close()
                t.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
