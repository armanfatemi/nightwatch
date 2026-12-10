"""Settings with defaults. Only ``daily_limit_usd`` needs setting by the user.

Read from ``plugins.entries.nightwatch.settings`` in the agent's ``config.yaml`` (through
``ctx.get_config`` inside Hermes, or straight from the file for the out-of-process check).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

DEFAULTS: dict[str, Any] = {
    "daily_limit_usd": None,      # required for limits; with none set nightwatch only records
    "run_limit_usd": None,        # defaults to the daily limit
    "alert_webhook": None,        # POST JSON here
    "alert_to": None,             # or a Hermes delivery target, e.g. "telegram" (uses `hermes send`)
    "stuck_after_minutes": 120,   # a cron run older than this is stuck
    "missed_grace_minutes": 10,   # a due job with no run after this long never started
    "prices": {},                 # {"model": {"input": usd_per_mtok, "output": usd_per_mtok}}
}


@dataclass
class Settings:
    daily_limit_usd: Optional[float] = None
    run_limit_usd: Optional[float] = None
    alert_webhook: Optional[str] = None
    alert_to: Optional[str] = None
    stuck_after_minutes: float = 120
    missed_grace_minutes: float = 10
    prices: dict = field(default_factory=dict)

    @property
    def effective_run_limit(self) -> Optional[float]:
        return self.run_limit_usd if self.run_limit_usd is not None else self.daily_limit_usd


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build(get: Callable[[str, Any], Any]) -> Settings:
    return Settings(
        daily_limit_usd=_num(get("daily_limit_usd", None)),
        run_limit_usd=_num(get("run_limit_usd", None)),
        alert_webhook=get("alert_webhook", None) or None,
        alert_to=get("alert_to", None) or None,
        stuck_after_minutes=_num(get("stuck_after_minutes", None)) or DEFAULTS["stuck_after_minutes"],
        missed_grace_minutes=_num(get("missed_grace_minutes", None)) or DEFAULTS["missed_grace_minutes"],
        prices=get("prices", None) or {},
    )


def from_ctx(ctx) -> Settings:
    return build(lambda key, default: ctx.get_config(key, default=default))


def hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def from_file(home: Optional[Path] = None) -> Settings:
    """For the out-of-process check: read config.yaml directly (Hermes may not be running)."""
    home = home or hermes_home()
    data: dict = {}
    try:
        from hermes_cli.config import load_config_readonly  # public module
        data = load_config_readonly() or {}
    except Exception:
        try:
            import json  # a config written as JSON is valid YAML
            data = json.loads((home / "config.yaml").read_text()) or {}
        except Exception:
            data = {}
    entry = (((data.get("plugins") or {}).get("entries") or {}).get("nightwatch") or {})
    settings = entry.get("settings") or {}
    return build(lambda key, default: settings.get(key, default))
