"""CLI entrypoint for PersonifyHealthRewards."""

from __future__ import annotations

import argparse
import sys

from .browser import discover_portal, interactive_login
from .config import load_config
from .runner import run_automation


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="personify-health-rewards",
        description="Automated daily rewards & tracker runner for app.personifyhealth.com",
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="Open a headed browser (via noVNC in Docker) to sign in and save the session.",
    )
    parser.add_argument(
        "--discover",
        action="store_true",
        help="Inspect portal pages, save full-page screenshots, and list visible buttons/trackers.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Run even if a successful run was already recorded today.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Detect matching cards/trackers without clicking them.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run Chromium with a visible window instead of headless.",
    )
    parser.add_argument(
        "--window-jitter",
        action="store_true",
        help="Apply randomized start delay based on SCHEDULE_JITTER_MINUTES.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config()

    if args.login:
        ok = interactive_login(cfg)
        return 0 if ok else 1

    if args.discover:
        discover_portal(cfg, headless=not args.headed)
        return 0

    return run_automation(
        cfg,
        force=args.force,
        dry_run=args.dry_run,
        headless=not args.headed,
        window_jitter=args.window_jitter,
    )


if __name__ == "__main__":
    sys.exit(main())
