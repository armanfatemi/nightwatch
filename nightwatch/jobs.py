"""Dead-job check: read Hermes's cron store read-only and alert once per problem.

Runs from ``hermes nightwatch check``, which a system timer calls every few minutes. It does not
need the gateway, so it still works when the gateway is the thing that died.

Three problems, each alerted once (dedup keys in the ledger):

* never started: an enabled job's ``next_run_at`` is past by more than the grace and no run was
  claimed for it. This is what a dead or stale gateway looks like.
* died: a run row still says ``claimed``/``running`` but its process is gone, or Hermes itself
  marked the run ``unknown`` (owner vanished mid-run).
* stuck: a run that is still going after ``stuck_after_minutes``.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from . import alerts
from .config import Settings, hermes_home
from .ledger import Ledger

LOOKBACK = timedelta(hours=24)   # older run rows are history, not news


@dataclass
class Problem:
    kind: str        # never_started | died | stuck
    key: str
    job_id: str
    job_name: str
    text: str


def _parse(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False
    return True


def load_jobs(home: Path) -> list[dict]:
    path = home / "cron" / "jobs.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    return [j for j in (jobs or []) if isinstance(j, dict)]


def load_runs(home: Path) -> list[dict]:
    path = home / "cron" / "executions.db"
    if not path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT * FROM executions")]
        conn.close()
        return rows
    except sqlite3.Error:
        return []


def find_problems(settings: Settings, home: Path, now: Optional[datetime] = None) -> list[Problem]:
    now = now or datetime.now(timezone.utc)
    jobs = load_jobs(home)
    runs = load_runs(home)
    names = {j.get("id"): (j.get("name") or j.get("id")) for j in jobs}
    grace = timedelta(minutes=float(settings.missed_grace_minutes))
    stuck_after = timedelta(minutes=float(settings.stuck_after_minutes))
    problems: list[Problem] = []

    # never started
    for job in jobs:
        if not job.get("enabled", True) or job.get("state") in ("paused", "completed"):
            continue
        due = _parse(job.get("next_run_at"))
        if due is None or now - due <= grace:
            continue
        claimed_since = [r for r in runs if r.get("job_id") == job.get("id")
                         and (_parse(r.get("claimed_at")) or now) >= due - timedelta(minutes=1)
                         and r.get("status") != "missed"]
        if claimed_since:
            continue
        late = int((now - due).total_seconds() // 60)
        problems.append(Problem(
            "never_started", f"never_started:{job['id']}:{job.get('next_run_at')}", job["id"],
            names[job["id"]],
            f"Scheduled job '{names[job['id']]}' was due at {job.get('next_run_at')} and has not started "
            f"({late} min late). Is the Hermes gateway running? Try `hermes cron status`."))

    # died and stuck
    for run in runs:
        job_id = run.get("job_id") or ""
        name = names.get(job_id, job_id)
        claimed = _parse(run.get("claimed_at"))
        started = _parse(run.get("started_at")) or claimed
        if claimed is None or now - claimed > LOOKBACK:
            continue
        status = run.get("status")
        if status in ("claimed", "running"):
            if not _pid_alive(run.get("pid")):
                problems.append(Problem(
                    "died", f"died:{run['id']}", job_id, name,
                    f"Scheduled job '{name}' died mid-run: its process (pid {run.get('pid')}) is gone "
                    f"and the run never finished (started {run.get('started_at') or run.get('claimed_at')})."))
            elif started is not None and now - started > stuck_after:
                mins = int((now - started).total_seconds() // 60)
                problems.append(Problem(
                    "stuck", f"stuck:{run['id']}", job_id, name,
                    f"Scheduled job '{name}' has been running for {mins} min (limit "
                    f"{int(settings.stuck_after_minutes)} min). It may be looping or hung."))
        elif status == "unknown":
            problems.append(Problem(
                "died", f"died:{run['id']}", job_id, name,
                f"Scheduled job '{name}' died mid-run: Hermes marked the run 'unknown' "
                f"({(run.get('error') or 'owner process vanished')[:200]})."))
    return problems


def check(settings: Settings, home: Optional[Path] = None, ledger: Optional[Ledger] = None,
          now: Optional[datetime] = None) -> list[Problem]:
    """Find problems and alert each new one exactly once. Returns the newly alerted problems."""
    home = home or hermes_home()
    ledger = ledger or Ledger()
    fresh = []
    for p in find_problems(settings, home, now):
        if ledger.claim_alert(p.key, p.kind, p.text):
            alerts.send(settings, p.kind, p.text, job_id=p.job_id, job_name=p.job_name)
            fresh.append(p)
    return fresh
