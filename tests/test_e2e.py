"""End-to-end tests: real Hermes, the plugin installed by the documented route, a mock model.

Run:  vendor/hermes-venv/bin/python -m unittest tests.test_e2e -v
(about 5 minutes; most of it is two plugin installs and Hermes start-up per call)
"""

from __future__ import annotations

import math
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness as h  # noqa: E402


def setUpModule():
    h.start_servers()


def _reset(home: h.Home) -> None:
    (home.path / "plugin-data" / "nightwatch" / "ledger.db").unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        (home.path / "plugin-data" / "nightwatch" / f"ledger.db{suffix}").unlink(missing_ok=True)
    h.reset_alerts()


class SpendTests(unittest.TestCase):
    home: h.Home

    @classmethod
    def setUpClass(cls):
        cls.home = h.Home("spend", {"daily_limit_usd": 100})

    @classmethod
    def tearDownClass(cls):
        cls.home.stop_gateways()

    def setUp(self):
        _reset(self.home)

    # DoD 1 -------------------------------------------------------------------------------------
    def test_installed_by_documented_route_without_dependencies(self):
        self.assertIn("Plugin nightwatch enabled", self.home.install_output)
        listing = self.home.hermes("plugins", "list", "--plain", "--no-bundled").stdout
        self.assertRegex(listing, r"enabled\s+git\s+\S+\s+nightwatch")
        snap = h.WORK / "snapshot"
        validate = self.home.hermes("plugins", "validate", str(snap))
        self.assertEqual(validate.returncode, 0, validate.stdout + validate.stderr)
        self.assertIn("python dependencies — none declared", validate.stdout)
        self.assertIn("security scan — safe", validate.stdout)

    # DoD 2a ------------------------------------------------------------------------------------
    def test_runaway_loop_is_stopped_at_the_run_limit(self):
        self.home.set_settings(run_limit_usd=0.30, daily_limit_usd=100)
        h.mock_script(mode="runaway", cost=0.05)
        result = self.home.chat("tidy up my todos")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Stopped by nightwatch", result.stdout)
        calls = h.mock_calls()
        # $0.05 a call crosses $0.30 on call 6; nightwatch refuses call 7 before it is sent.
        self.assertEqual(len(calls), 6)
        alerts = h.alerts_received("run_limit")
        self.assertEqual(len(alerts), 1, alerts)
        self.assertEqual(len(h.alerts_received()), 1)

    # DoD 2b ------------------------------------------------------------------------------------
    def test_daily_limit_holds_across_runs(self):
        self.home.set_settings(run_limit_usd=10, daily_limit_usd=0.20)
        h.mock_script(mode="reply", cost=0.05)
        outputs = [self.home.chat(f"run {i}: say ok").stdout for i in range(6)]
        # Runs 1-4 spend $0.05 each and reach $0.20; runs 5 and 6 are refused before any call.
        self.assertEqual(len(h.mock_calls()), 4)
        for out in outputs[4:]:
            self.assertIn("Stopped by nightwatch", out)
        self.assertEqual(len(h.alerts_received("daily_limit")), 1)
        self.assertTrue(math.isclose(sum(r[1] for r in self.home.ledger_rows()), 0.20, abs_tol=1e-9))

    # DoD 2c ------------------------------------------------------------------------------------
    def test_recorded_cost_is_the_providers_figure_not_hermes_estimate(self):
        self.home.set_settings(run_limit_usd=100, daily_limit_usd=100)
        h.mock_script(mode="reply", cost=0.0123)
        for i in range(3):
            self.home.chat(f"question {i}")
        calls = h.mock_calls()
        rows = self.home.ledger_rows()
        self.assertEqual(len(rows), len(calls))
        self.assertEqual([r[1] for r in rows], [c["cost"] for c in calls])   # exact, call by call
        self.assertEqual({r[2] for r in rows}, {"provider"})
        run_ids = {r[0] for r in rows}
        hermes = [r for r in self.home.hermes_cost_rows() if r[0] in run_ids]
        self.assertEqual(len(hermes), 3)
        for _sid, _n, estimated, actual, status in hermes:
            self.assertNotAlmostEqual(estimated, 0.0123, places=4)   # Hermes's own figure differs
            self.assertEqual(status, "estimated")


class JobTests(unittest.TestCase):
    home: h.Home

    @classmethod
    def setUpClass(cls):
        cls.home = h.Home("jobs", {"daily_limit_usd": 100, "missed_grace_minutes": 5,
                                   "stuck_after_minutes": 0.05})

    def setUp(self):
        _reset(self.home)
        self.home.stop_gateways()   # no stray gateway may tick these jobs behind the test's back
        h.mock_script(mode="reply", cost=0.01)
        self.gateway = None

    def start_gateway(self):
        """Agent cron jobs only run under a gateway; the job runs inside the gateway process."""
        self.gateway = self.home.popen_hermes("gateway", "run")
        self.assertTrue(h.wait_for(lambda: (self.home.path / "gateway.pid").exists(), 60))

    def stop_gateway(self, sig=signal.SIGTERM):
        if self.gateway and self.gateway.poll() is None:
            os.killpg(self.gateway.pid, sig)
            self.gateway.wait(timeout=60)

    def tearDown(self):
        self.stop_gateway()
        # Each test starts with no jobs and no run history.
        jobs_file = self.home.path / "cron" / "jobs.json"
        if jobs_file.exists():
            jobs_file.write_text('{"jobs": []}')
        for name in ("executions.db", "executions.db-wal", "executions.db-shm"):
            (self.home.path / "cron" / name).unlink(missing_ok=True)

    def check(self) -> str:
        r = self.home.hermes("nightwatch", "check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    # DoD 2d ------------------------------------------------------------------------------------
    def test_job_that_never_starts_raises_one_alert(self):
        job = self.home.add_job("nightly-report")
        self.home.set_job_due(job, minutes_ago=30)        # the gateway was down at its slot
        for _ in range(3):
            self.check()
        alerts = h.alerts_received("never_started")
        self.assertEqual(len(alerts), 1, alerts)
        self.assertIn("nightly-report", alerts[0]["text"])

    # DoD 2e ------------------------------------------------------------------------------------
    def test_job_killed_mid_run_raises_one_alert(self):
        h.mock_script(mode="reply", cost=0.01, delay=60)
        job = self.home.add_job("inbox-sweep")
        self.home.set_job_due(job, minutes_ago=0.1)
        self.start_gateway()
        running = h.wait_for(lambda: [r for r in self.home.runs() if r["status"] == "running"], 120)
        self.assertTrue(running, "the job never started")
        self.assertEqual(running[0]["pid"], self.gateway.pid)   # the run lives in the gateway
        self.stop_gateway(signal.SIGKILL)                         # kill -9 mid-run
        for _ in range(3):
            self.check()
        alerts = h.alerts_received("died")
        self.assertEqual(len(alerts), 1, alerts)
        self.assertIn("inbox-sweep", alerts[0]["text"])
        self.assertEqual(len(h.alerts_received()), 1)

    # stuck (part of DoD behaviour 3) -----------------------------------------------------------
    def test_job_stuck_past_limit_raises_one_alert(self):
        h.mock_script(mode="reply", cost=0.01, delay=20)
        job = self.home.add_job("slow-digest")
        self.home.set_job_due(job, minutes_ago=0.1)
        self.start_gateway()
        self.assertTrue(h.wait_for(lambda: [r for r in self.home.runs() if r["status"] == "running"], 120))
        time.sleep(5)                                      # past stuck_after_minutes (3 s)
        for _ in range(3):
            self.check()
        self.assertEqual(len(h.alerts_received("stuck")), 1, h.alerts_received())
        h.wait_for(lambda: [r for r in self.home.runs() if r["status"] == "completed"], 120)

    # DoD 2f ------------------------------------------------------------------------------------
    def test_healthy_job_raises_no_alert(self):
        job = self.home.add_job("healthy")
        self.home.set_job_due(job, minutes_ago=0.1)
        self.start_gateway()
        done = h.wait_for(lambda: [r for r in self.home.runs() if r["status"] == "completed"], 120)
        self.assertTrue(done, self.home.runs())
        for _ in range(3):
            self.check()
        self.assertEqual(h.alerts_received(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
