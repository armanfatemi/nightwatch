"""Deliver an alert: a webhook POST, a Hermes channel via `hermes send`, and always the log."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("nightwatch")


def _hermes_argv() -> list[str]:
    exe = shutil.which("hermes")
    if exe:
        return [exe]
    try:
        import hermes_cli.main as main_mod  # running inside Hermes: use the same interpreter
        return [sys.executable, str(Path(main_mod.__file__))]
    except Exception:
        return ["hermes"]


def send(settings, kind: str, text: str, **details: Any) -> dict:
    """Never raises. Returns what was attempted, for tests and the CLI."""
    payload = {"source": "nightwatch", "kind": kind, "text": text, "at": time.time(), **details}
    result: dict = {"logged": True}
    logger.warning("nightwatch %s: %s", kind, text)
    if getattr(settings, "alert_webhook", None):
        try:
            req = urllib.request.Request(
                settings.alert_webhook, data=json.dumps(payload, default=str).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "nightwatch"}, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                result["webhook"] = resp.status
        except Exception as exc:
            result["webhook_error"] = str(exc)
            logger.warning("nightwatch webhook failed: %s", exc)
    if getattr(settings, "alert_to", None):
        try:
            # Detached: a slow platform must not hold up the agent loop.
            subprocess.Popen(_hermes_argv() + ["send", "--to", str(settings.alert_to), f"[nightwatch] {text}"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            result["hermes_send"] = settings.alert_to
        except Exception as exc:
            result["hermes_send_error"] = str(exc)
    return result
