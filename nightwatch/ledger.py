"""On-disk ledger: one row per model call, plus the keys of alerts already sent.

SQLite in WAL mode under ``<HERMES_HOME>/plugin-data/nightwatch/``, so cron workers, kanban
workers, the gateway and the out-of-process check all share it.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    day TEXT NOT NULL,
    run_id TEXT NOT NULL,
    cron_job TEXT,
    model TEXT,
    provider TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL NOT NULL,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS calls_run ON calls(run_id);
CREATE INDEX IF NOT EXISTS calls_day ON calls(day);
CREATE TABLE IF NOT EXISTS alerts (
    key TEXT PRIMARY KEY,
    at REAL NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);
"""

_lock = threading.Lock()


def data_dir() -> Path:
    try:
        from plugins.plugin_storage import plugin_data_dir
        return Path(plugin_data_dir("nightwatch"))
    except Exception:
        from .config import hermes_home
        path = hermes_home() / "plugin-data" / "nightwatch"
        path.mkdir(parents=True, exist_ok=True)
        return path


def today(at: Optional[float] = None) -> str:
    return datetime.fromtimestamp(at or time.time()).strftime("%Y-%m-%d")


class Ledger:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else data_dir() / "ledger.db"

    @contextmanager
    def _conn(self):
        # Opened per use and closed after: the gateway is long-lived and serves many runs, and the
        # file may be replaced or removed under it, so never cache a handle or assume the schema.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.executescript(_SCHEMA)
            yield conn
        finally:
            conn.close()

    def record(self, *, run_id: str, cost_usd: float, source: str, model: str = "", provider: str = "",
               input_tokens: int = 0, output_tokens: int = 0, cron_job: Optional[str] = None,
               at: Optional[float] = None) -> None:
        at = at or time.time()
        with _lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO calls(at, day, run_id, cron_job, model, provider, input_tokens, output_tokens,"
                " cost_usd, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (at, today(at), run_id, cron_job, model, provider, input_tokens, output_tokens,
                 float(cost_usd), source),
            )

    def run_total(self, run_id: str) -> float:
        with self._conn() as conn:
            row = conn.execute("SELECT COALESCE(SUM(cost_usd),0) FROM calls WHERE run_id=?", (run_id,)).fetchone()
        return float(row[0])

    def day_total(self, day: Optional[str] = None) -> float:
        with self._conn() as conn:
            row = conn.execute("SELECT COALESCE(SUM(cost_usd),0) FROM calls WHERE day=?",
                               (day or today(),)).fetchone()
        return float(row[0])

    def runs(self, day: Optional[str] = None) -> list[tuple]:
        """(run_id, cron_job, calls, cost, sources, first_at, last_at) for one day, newest last."""
        with self._conn() as conn:
            return conn.execute(
                "SELECT run_id, MAX(cron_job), COUNT(*), SUM(cost_usd), GROUP_CONCAT(DISTINCT source),"
                " MIN(at), MAX(at) FROM calls WHERE day=? GROUP BY run_id ORDER BY MIN(at)",
                (day or today(),),
            ).fetchall()

    def calls(self, run_id: str) -> list[tuple]:
        with self._conn() as conn:
            return conn.execute(
                "SELECT at, model, input_tokens, output_tokens, cost_usd, source FROM calls WHERE run_id=?"
                " ORDER BY id", (run_id,)).fetchall()

    def claim_alert(self, key: str, kind: str, text: str) -> bool:
        """True exactly once per key, across processes."""
        with _lock, self._conn() as conn:
            cur = conn.execute("INSERT OR IGNORE INTO alerts(key, at, kind, text) VALUES (?,?,?,?)",
                               (key, time.time(), kind, text))
            return cur.rowcount == 1

    def alerts(self) -> list[tuple]:
        with self._conn() as conn:
            return conn.execute("SELECT at, kind, key, text FROM alerts ORDER BY at").fetchall()
