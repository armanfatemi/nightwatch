"""End-to-end harness: a throwaway Hermes home, the mock model, the test webhook, and the plugin
installed by the documented route (``hermes plugins install file://... --enable``).

Hermes is the local install in ``vendor/hermes-venv`` (override with ``NIGHTWATCH_HERMES``).
Nothing here touches ``~/.hermes`` or spends money.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".work"
HERMES = os.environ.get("NIGHTWATCH_HERMES") or str(ROOT / "vendor" / "hermes-venv" / "bin" / "hermes")
MOCK_PORT = int(os.environ.get("NIGHTWATCH_MOCK_PORT", "18180"))
HOOK_PORT = int(os.environ.get("NIGHTWATCH_HOOK_PORT", "18190"))

sys.path.insert(0, str(ROOT / "tests"))
import mock_llm  # noqa: E402
import webhook  # noqa: E402

_servers: dict = {}


def start_servers() -> None:
    if not _servers:
        _servers["mock"] = mock_llm.serve(MOCK_PORT)
        _servers["hook"] = webhook.serve(HOOK_PORT)


def _http(method: str, url: str, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read() or b"null")


def mock_script(**script) -> None:
    script.setdefault("reset_calls", True)
    base = {"mode": "reply", "cost": 0.05, "reply": "ok", "prompt_tokens": 1000, "completion_tokens": 50,
            "delay": 0.0}
    _http("POST", f"http://127.0.0.1:{MOCK_PORT}/_admin/script", {**base, **script})


def mock_calls() -> list[dict]:
    return _http("GET", f"http://127.0.0.1:{MOCK_PORT}/_admin/calls")["calls"]


def alerts_received(kind: str | None = None) -> list[dict]:
    got = [r["body"] for r in _http("GET", f"http://127.0.0.1:{HOOK_PORT}/_received")]
    return [g for g in got if kind is None or g.get("kind") == kind]


def reset_alerts() -> None:
    _http("POST", f"http://127.0.0.1:{HOOK_PORT}/_reset", {})


def snapshot_repo() -> Path:
    """A git repo holding the current working tree (tracked + new files), so the documented
    install route tests what is on disk, not only the last commit."""
    snap = WORK / "snapshot"
    shutil.rmtree(snap, ignore_errors=True)
    snap.mkdir(parents=True)
    files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, text=True,
                           capture_output=True, check=True).stdout.split()
    for rel in files:
        src = ROOT / rel
        if not src.is_file():
            continue
        dst = snap / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    git = ["git", "-c", "user.name=test", "-c", "user.email=test@localhost"]
    subprocess.run(git + ["init", "-q"], cwd=snap, check=True)
    subprocess.run(git + ["add", "-A"], cwd=snap, check=True)
    subprocess.run(git + ["commit", "-qm", "snapshot"], cwd=snap, check=True)
    return snap


class Home:
    """One throwaway HERMES_HOME with nightwatch installed."""

    def __init__(self, name: str, settings: dict | None = None, install: bool = True) -> None:
        self.path = WORK / "homes" / name
        shutil.rmtree(self.path, ignore_errors=True)
        self.path.mkdir(parents=True)
        self.settings = {"alert_webhook": f"http://127.0.0.1:{HOOK_PORT}/alerts", **(settings or {})}
        self.write_config()
        self.install_output = ""
        if install:
            snap = snapshot_repo()
            r = self.hermes("plugins", "install", f"file://{snap}", "--enable", timeout=300)
            self.install_output = r.stdout + r.stderr
            if r.returncode != 0:
                raise RuntimeError(f"install failed:\n{self.install_output}")

    def write_config(self) -> None:
        """First write: plain JSON, which is valid YAML. Later changes go through `hermes config set`."""
        cfg = {
            "model": {"default": mock_llm.MODEL_ID, "provider": "custom",
                      "base_url": f"http://127.0.0.1:{MOCK_PORT}/v1", "api_key": "mock-key",
                      "context_length": 128000},
            "plugins": {"entries": {"nightwatch": {"settings": self.settings}}},
        }
        (self.path / "config.yaml").write_text(json.dumps(cfg, indent=2))

    def set_settings(self, **changes) -> None:
        for key, value in changes.items():
            self.settings[key] = value
            self.hermes("config", "set", f"plugins.entries.nightwatch.settings.{key}", str(value), check=True)

    @property
    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "OPENAI_", "OPENROUTER_",
                                                                       "ANTHROPIC_"))}
        env["HERMES_HOME"] = str(self.path)
        env["NO_COLOR"] = "1"
        return env

    def hermes(self, *args: str, timeout: float = 300, check: bool = False) -> subprocess.CompletedProcess:
        r = subprocess.run([HERMES, *args], env=self.env, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        if check and r.returncode != 0:
            raise RuntimeError(f"hermes {' '.join(args)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
        return r

    def popen_hermes(self, *args: str) -> subprocess.Popen:
        return subprocess.Popen([HERMES, *args], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, text=True, start_new_session=True)

    def chat(self, prompt: str, timeout: float = 300) -> subprocess.CompletedProcess:
        return self.hermes("chat", "-q", prompt, timeout=timeout)

    # ledger and Hermes's own records ----------------------------------------------------------

    def ledger_rows(self) -> list[tuple]:
        db = self.path / "plugin-data" / "nightwatch" / "ledger.db"
        if not db.exists():
            return []
        with sqlite3.connect(db) as conn:
            return conn.execute("SELECT run_id, cost_usd, source FROM calls ORDER BY id").fetchall()

    def hermes_cost_rows(self) -> list[tuple]:
        with sqlite3.connect(self.path / "state.db") as conn:
            return conn.execute("SELECT session_id, api_call_count, estimated_cost_usd, actual_cost_usd,"
                                " cost_status FROM session_model_usage").fetchall()

    # cron --------------------------------------------------------------------------------------

    def add_job(self, name: str, schedule: str = "every 1h", prompt: str = "say ok") -> str:
        r = self.hermes("cron", "add", "--name", name, "--deliver", "local", schedule, prompt, check=True)
        for line in r.stdout.splitlines():
            if line.startswith("Created job:"):
                return line.split(":", 1)[1].strip()
        raise RuntimeError(r.stdout)

    def set_job_due(self, job_id: str, minutes_ago: float) -> None:
        """Make a job look due ``minutes_ago`` (what a stopped gateway leaves behind)."""
        path = self.path / "cron" / "jobs.json"
        data = json.loads(path.read_text())
        due = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
        for job in data["jobs"]:
            if job["id"] == job_id:
                job["next_run_at"] = due
        path.write_text(json.dumps(data, indent=2))

    def runs(self) -> list[dict]:
        db = self.path / "cron" / "executions.db"
        if not db.exists():
            return []
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute("SELECT * FROM executions ORDER BY claimed_at")]

    def stop_gateways(self) -> None:
        """Stop any gateway Hermes started for this home (only ours: matched by HERMES_HOME pidfile)."""
        pidfile = self.path / "gateway.pid"
        try:
            pid = json.loads(pidfile.read_text()).get("pid")
            os.kill(int(pid), signal.SIGTERM)
        except Exception:
            pass


def wait_for(pred, timeout: float = 60, every: float = 0.25):
    end = time.time() + timeout
    while time.time() < end:
        value = pred()
        if value:
            return value
        time.sleep(every)
    return None
