"""Spend limits: record every call, stop the run (or alert) once a limit is crossed."""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import Any, Callable, Optional

from . import alerts
from .config import Settings
from .cost import cost_of
from .ledger import Ledger, today

logger = logging.getLogger("nightwatch")

# The only wire whose response shape nightwatch can fake to end the tool loop cleanly.
STOPPABLE_WIRES = {"chat_completions"}


def _fmt(usd: float) -> str:
    return f"${usd:,.2f}"


class Guard:
    def __init__(self, settings_fn: Callable[[], Settings], ledger: Optional[Ledger] = None,
                 cron_fn: Callable[[], Any] = lambda: None) -> None:
        self._settings_fn = settings_fn
        self._ledger = ledger
        self._cron_fn = cron_fn

    @property
    def ledger(self) -> Ledger:
        if self._ledger is None:
            self._ledger = Ledger()
        return self._ledger

    # -- checks ---------------------------------------------------------------------------------

    def over_limit(self, run_id: str) -> Optional[str]:
        """A one-line reason if this run or today is at or past its limit, else None.

        Fails closed: if a limit is set and the ledger cannot be read, that is a reason to stop.
        (Hermes skips a middleware that raises, so an exception here would silently lift the cap.)
        """
        s = self._settings_fn()
        try:
            return self._over_limit(s, run_id)
        except Exception as exc:
            logger.exception("nightwatch could not read its ledger")
            if s.daily_limit_usd is None and s.effective_run_limit is None:
                return None
            return f"nightwatch could not read its spend ledger ({type(exc).__name__}), so it cannot prove the run is under its limit"

    def _over_limit(self, s: Settings, run_id: str) -> Optional[str]:
        if s.daily_limit_usd is not None:
            spent = self.ledger.day_total()
            if spent >= s.daily_limit_usd:
                return f"today's spend {_fmt(spent)} reached the daily limit of {_fmt(s.daily_limit_usd)}"
        run_limit = s.effective_run_limit
        if run_limit is not None and run_id:
            spent = self.ledger.run_total(run_id)
            if spent >= run_limit:
                return f"this run spent {_fmt(spent)}, reaching its limit of {_fmt(run_limit)}"
        return None

    def _alert_crossing(self, run_id: str, reason: str, cron_job: Optional[str]) -> None:
        s = self._settings_fn()
        if reason.startswith("today"):
            kind, key = "daily_limit", f"daily_limit:{today()}"
        elif reason.startswith("nightwatch could not"):
            kind, key = "ledger_error", f"ledger_error:{run_id}"
        else:
            kind, key = "run_limit", f"run_limit:{run_id}"
        text = f"Spend limit reached: {reason}. Further model calls are refused."
        if cron_job:
            text += f" (cron job {cron_job})"
        try:
            first = self.ledger.claim_alert(key, kind, text)
            details = {"run_spent": round(self.ledger.run_total(run_id), 6),
                       "day_spent": round(self.ledger.day_total(), 6)}
        except Exception:
            first, details = True, {}   # cannot dedupe without the ledger: alert rather than stay silent
        if first:
            alerts.send(s, kind, text, run_id=run_id, cron_job=cron_job, **details)

    def _cron_job(self) -> Optional[str]:
        try:
            run = self._cron_fn()
            return f"{run.job_name or run.job_id}" if run is not None else None
        except Exception:
            return None

    # -- middleware -------------------------------------------------------------------------------

    def llm_request(self, request: dict, base_url: str = "", **_: Any) -> Optional[dict]:
        """Ask OpenRouter to put the real cost in the response (Hermes does not)."""
        if "openrouter.ai" not in (base_url or ""):
            return None
        extra = dict(request.get("extra_body") or {})
        usage = dict(extra.get("usage") or {})
        if usage.get("include"):
            return None
        usage["include"] = True
        extra["usage"] = usage
        return {"request": {**request, "extra_body": extra}, "source": "nightwatch",
                "reason": "request provider-reported cost"}

    def llm_execution(self, request: dict, next_call: Callable, session_id: str = "", model: str = "",
                      provider: str = "", base_url: str = "", api_mode: str = "", **_: Any) -> Any:
        run_id = session_id or "unknown"
        cron_job = self._cron_job()
        reason = self.over_limit(run_id)
        if reason:
            self._alert_crossing(run_id, reason, cron_job)
            if api_mode in STOPPABLE_WIRES:
                logger.warning("nightwatch refused a model call: %s", reason)
                return stop_response(f"Stopped by nightwatch: {reason}. No further model calls will be made "
                                     f"in this run.", model=model)
            # Other wires: cannot fake a reply; tools and the next turn are blocked by the hooks.

        response = next_call(request)
        try:
            s = self._settings_fn()
            c = cost_of(response, model=model, base_url=base_url, user_prices=s.prices)
            self.ledger.record(run_id=run_id, cost_usd=c.usd, source=c.source, model=model or "",
                               provider=provider or "", input_tokens=c.input_tokens,
                               output_tokens=c.output_tokens, cron_job=cron_job)
            crossed = self.over_limit(run_id)
            if crossed:
                self._alert_crossing(run_id, crossed, cron_job)  # alert at the crossing, not later
        except Exception:
            logger.exception("nightwatch could not record a call")
        return response

    # -- hooks ------------------------------------------------------------------------------------

    def pre_tool_call(self, tool_name: str = "", session_id: str = "", **kwargs: Any) -> Optional[dict]:
        run_id = session_id or kwargs.get("task_id") or ""
        reason = self.over_limit(run_id)
        if reason:
            return {"action": "block", "message": f"Blocked by nightwatch: {reason}. Stop and report to the user."}
        return None

    def pre_llm_call(self, session_id: str = "", **_: Any) -> Optional[dict]:
        reason = self.over_limit(session_id or "")
        if reason:
            self._alert_crossing(session_id or "", reason, self._cron_job())
            return {"action": "block", "message": f"Stopped by nightwatch: {reason}."}
        return None


def stop_response(text: str, *, model: str = "") -> Any:
    """A final assistant reply with no tool calls, in the shape Hermes builds for chat-completions
    streams (``agent/chat_completion_helpers.py``), so the tool loop ends normally."""
    message = SimpleNamespace(role="assistant", content=text, tool_calls=None, reasoning_content=None,
                              refusal=None)
    usage = SimpleNamespace(prompt_tokens=0, completion_tokens=0, total_tokens=0)
    return SimpleNamespace(id=f"nightwatch-stop-{uuid.uuid4().hex[:8]}", model=model, usage=usage,
                           provider=None,
                           choices=[SimpleNamespace(index=0, message=message, finish_reason="stop")])
