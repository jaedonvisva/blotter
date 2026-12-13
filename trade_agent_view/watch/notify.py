"""Telling the user: a macOS notification by default, or whatever command they choose."""
from __future__ import annotations

import logging
import subprocess
import sys
from typing import Callable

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


def notifier(command: list | bool | None = None) -> Callable[[str, str], None]:
    """How alerts reach the user. A command gets the title and the text as its last two arguments, never in a shell."""
    if command is None or command is True:
        return desktop

    def send(title: str, body: str) -> None:
        print(f"! {title}: {body}", flush=True)
        if not command:
            return
        try:
            subprocess.run([*command, title, body], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("could not run the notify command: %s", exc)

    return send
