"""Discord webhook notifications with optional screenshot attachments."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import requests


def send_discord_notification(
    webhook_url: str,
    title: str,
    description: str,
    color: int = 0x2ECC71,
    fields: Optional[list[dict[str, object]]] = None,
    screenshot_path: Optional[Path] = None,
    url: Optional[str] = None,
) -> bool:
    """Send an embed message (and optional PNG screenshot) to a Discord webhook."""
    if not webhook_url:
        return False

    embed: dict[str, object] = {
        "title": title,
        "description": description,
        "color": color,
    }
    if url:
        embed["url"] = url
    if fields:
        embed["fields"] = fields

    payload = {"embeds": [embed]}

    try:
        if screenshot_path and screenshot_path.exists():
            embed["image"] = {"url": f"attachment://{screenshot_path.name}"}
            with screenshot_path.open("rb") as fh:
                resp = requests.post(
                    webhook_url,
                    data={"payload_json": json.dumps(payload)},
                    files={"file": (screenshot_path.name, fh, "image/png")},
                    timeout=15,
                )
        else:
            resp = requests.post(webhook_url, json=payload, timeout=15)

        if resp.status_code >= 400:
            print(f"[discord] Webhook returned HTTP {resp.status_code}: {resp.text[:200]}")
            return False
        return True
    except Exception as exc:
        print(f"[discord] Failed to send webhook: {exc}")
        return False
