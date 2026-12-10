"""Fast tests that need no Hermes. Run: python -m unittest tests.test_unit -v"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nightwatch.config import Settings  # noqa: E402
from nightwatch.cost import cost_of  # noqa: E402
from nightwatch.ledger import Ledger  # noqa: E402
from nightwatch.limits import Guard, stop_response  # noqa: E402


class PydanticLikeUsage:
    """The OpenAI SDK keeps unknown usage fields (OpenRouter's ``cost``) in ``model_extra``."""

    def __init__(self, **extra):
        self.prompt_tokens, self.completion_tokens = 1000, 50
        self.model_extra = extra


class CostTests(unittest.TestCase):
    def test_provider_cost_from_model_extra(self):
        c = cost_of(SimpleNamespace(usage=PydanticLikeUsage(cost=0.0421)), model="x", base_url="https://openrouter.ai/api/v1")
        self.assertEqual((c.usd, c.source), (0.0421, "provider"))

    def test_provider_cost_from_dict(self):
        c = cost_of({"usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.5}})
        self.assertEqual((c.usd, c.source), (0.5, "provider"))

    def test_local_endpoint_without_cost_is_free(self):
        c = cost_of(SimpleNamespace(usage=PydanticLikeUsage()), model="llama", base_url="http://localhost:11434/v1")
        self.assertEqual((c.usd, c.source), (0.0, "local"))

    def test_known_model_is_priced_from_table(self):
        c = cost_of(SimpleNamespace(usage=PydanticLikeUsage()), model="openai/gpt-4o", base_url="https://api.openai.com/v1")
        self.assertEqual(c.source, "estimate")
        self.assertAlmostEqual(c.usd, 1000 / 1e6 * 2.5 + 50 / 1e6 * 10.0)

    def test_unknown_model_gets_high_default_price(self):
        c = cost_of(SimpleNamespace(usage=PydanticLikeUsage()), model="mystery", base_url="https://api.example.com/v1")
        self.assertEqual(c.source, "estimate:default")
        self.assertGreater(c.usd, 0)

    def test_user_price_overrides_table(self):
        c = cost_of(SimpleNamespace(usage=PydanticLikeUsage()), model="gpt-4o", base_url="https://x/v1",
                    user_prices={"gpt-4o": {"input": 0, "output": 0}})
        self.assertEqual(c.usd, 0)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / "ledger.db")

    def tearDown(self):
        self.tmp.cleanup()

    def guard(self, **settings):
        return Guard(lambda: Settings(**settings), ledger=self.ledger)

    def test_stop_reply_has_no_tool_calls(self):
        r = stop_response("stop", model="m")
        self.assertEqual(r.choices[0].finish_reason, "stop")
        self.assertIsNone(r.choices[0].message.tool_calls)
        self.assertEqual(r.choices[0].message.content, "stop")

    def test_call_after_crossing_is_not_sent(self):
        g = self.guard(daily_limit_usd=100, run_limit_usd=0.10)
        sent = []

        def provider(req):
            sent.append(req)
            return SimpleNamespace(usage={"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.05})

        for _ in range(5):
            g.llm_execution({}, provider, session_id="s1", api_mode="chat_completions")
        self.assertEqual(len(sent), 2)

    def test_fails_closed_when_ledger_is_unreadable(self):
        broken = Ledger(Path(self.tmp.name) / "ok.db")
        broken.path = Path(self.tmp.name)          # a directory: every connect fails
        g = Guard(lambda: Settings(daily_limit_usd=5), ledger=broken)
        self.assertIn("could not read", g.over_limit("s1") or "")
        sent = []
        out = g.llm_execution({}, lambda r: sent.append(r), session_id="s1", api_mode="chat_completions")
        self.assertEqual(sent, [])
        self.assertIn("Stopped by nightwatch", out.choices[0].message.content)

    def test_no_limit_means_record_only(self):
        g = self.guard()
        self.assertIsNone(g.over_limit("s1"))

    def test_openrouter_requests_cost(self):
        out = self.guard().llm_request({"model": "m"}, base_url="https://openrouter.ai/api/v1")
        self.assertEqual(out["request"]["extra_body"]["usage"], {"include": True})
        self.assertIsNone(self.guard().llm_request({"model": "m"}, base_url="https://api.openai.com/v1"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
