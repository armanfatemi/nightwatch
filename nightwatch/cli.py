"""`hermes nightwatch report | check | alerts | test-alert`."""

from __future__ import annotations

import sys
from datetime import datetime

from . import alerts, config, jobs
from .ledger import Ledger, today


def _report(args) -> int:
    s = config.from_file()
    ledger = Ledger()
    day = getattr(args, "day", None) or today()
    rows = ledger.runs(day)
    print(f"nightwatch: spend on {day} (from the provider's own figures where reported)")
    if not rows:
        print("  no model calls recorded")
    for run_id, cron_job, calls, cost, sources, first, last in rows:
        when = datetime.fromtimestamp(first).strftime("%H:%M")
        label = f"cron:{cron_job}" if cron_job else run_id[:24]
        print(f"  {when}  {label:<28} {calls:>5} calls  ${cost:>9.4f}  [{sources}]")
    total = ledger.day_total(day)
    limit = f" of ${s.daily_limit_usd:.2f} daily limit" if s.daily_limit_usd is not None else " (no daily limit set)"
    print(f"  total ${total:.4f}{limit}")
    return 0


def _check(args) -> int:
    s = config.from_file()
    fresh = jobs.check(s)
    for p in fresh:
        print(f"ALERT {p.kind}: {p.text}")
    if not fresh and not getattr(args, "quiet", False):
        print("nightwatch: no new problems")
    return 0


def _alerts(args) -> int:
    for at, kind, key, text in Ledger().alerts():
        print(f"{datetime.fromtimestamp(at):%Y-%m-%d %H:%M}  {kind:<14} {text}")
    return 0


def _test_alert(args) -> int:
    s = config.from_file()
    if not (s.alert_webhook or s.alert_to):
        print("nightwatch: no alert_webhook or alert_to set; alerts only go to the log", file=sys.stderr)
    print(alerts.send(s, "test", "Test alert from nightwatch. If you can read this, alerts work."))
    return 0


def _dispatch(args) -> int:
    handler = {"report": _report, "check": _check, "alerts": _alerts, "test-alert": _test_alert}.get(
        getattr(args, "nightwatch_command", None) or "report")
    return handler(args)


def _setup(subparser) -> None:
    subs = subparser.add_subparsers(dest="nightwatch_command")
    rep = subs.add_parser("report", help="Show today's runs and what they cost")
    rep.add_argument("--day", help="YYYY-MM-DD (default today)")
    chk = subs.add_parser("check", help="Look for scheduled jobs that never started, died or are stuck")
    chk.add_argument("--quiet", action="store_true")
    subs.add_parser("alerts", help="List alerts already sent")
    subs.add_parser("test-alert", help="Send a test alert through the configured channel")
    subparser.set_defaults(func=_dispatch)


def register_cli(ctx) -> None:
    ctx.register_cli_command(name="nightwatch", help="Spend limits and dead-job alerts",
                             setup_fn=_setup, handler_fn=_dispatch)
