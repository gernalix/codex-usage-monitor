"""Request a narrowly scoped 1Password sender after notification policy checks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess


SWITCH = "CODEX_TELEGRAM_PROVIDER"


def enabled() -> bool:
    """Any explicit provider setting disables implicit fallback to local credentials."""
    return SWITCH in os.environ


def deliver(title: str, message: str) -> bool:
    if os.getenv(SWITCH) != "1password" or not title.strip() or not message.strip():
        return False
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "XDG_RUNTIME_DIR",
                                       "DBUS_SESSION_BUS_ADDRESS") if k in os.environ}
    env.update(PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8")
    sender = Path.home() / ".local/lib/1password-workflows/current/codex_telegram.py"
    try:
        # Keep the report off the command line. No credentials in the collector.
        completed = subprocess.run(
            ["/usr/bin/python3", "-I", "-B", str(sender), "--send"],
            input=json.dumps([title, message]).encode(), env=env, timeout=65,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0
