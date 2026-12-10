"""Produce the README's runaway transcript: real Hermes, the mock model, nightwatch installed.

Run: vendor/hermes-venv/bin/python tests/demo_runaway.py  → writes docs/runaway-demo.txt
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness as h  # noqa: E402

h.start_servers()
home = h.Home("demo", {"daily_limit_usd": 5, "run_limit_usd": 0.30})
h.mock_script(mode="runaway", cost=0.05)
h.reset_alerts()

out = [f"$ hermes config get plugins.entries.nightwatch.settings",
       home.hermes("config", "get", "plugins.entries.nightwatch.settings").stdout.strip().replace(
           f"http://127.0.0.1:{h.HOOK_PORT}/alerts", "http://127.0.0.1:18190/alerts"),
       "", '$ hermes chat -q "tidy up my todos"     # the mock model calls a tool forever, $0.05 a call']
chat = home.chat("tidy up my todos")
out.append(chat.stdout.strip())
out += ["", "$ hermes nightwatch report", home.hermes("nightwatch", "report").stdout.strip()]
out += ["", "# what the webhook received"]
for alert in h.alerts_received():
    out.append(json.dumps({k: alert[k] for k in ("kind", "text", "run_spent", "day_spent")}, indent=2))
out += ["", f"# calls the mock provider served: {len(h.mock_calls())}"]
home.stop_gateways()

text = "\n".join(out) + "\n"
(h.ROOT / "docs" / "runaway-demo.txt").write_text(text)
print(text)
