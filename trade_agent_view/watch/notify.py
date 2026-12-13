"""A desktop notification. macOS only for now."""
from __future__ import annotations

import logging
import subprocess
import sys

log = logging.getLogger("trade_agent_view")


def desktop_command(title: str, body: str) -> list[str]:
    # The text is passed as arguments, never pasted into the script: it comes from an agent and an exchange.
    return ["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
            "-e", "end run", title, body]


def desktop(title: str, body: str) -> None:
    print(f"! {title}: {body}", flush=True)
    if sys.platform != "darwin":
        return
    try:
        subprocess.run(desktop_command(title, body), capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("could not show a notification: %s", exc)
