"""nightwatch: true cost, a hard spend limit and dead-job alerts for Hermes Agent."""

from __future__ import annotations

from .nightwatch import config
from .nightwatch.cli import register_cli
from .nightwatch.limits import Guard


def register(ctx) -> None:
    guard = Guard(lambda: config.from_ctx(ctx), cron_fn=ctx.current_cron_execution)
    ctx.register_middleware("llm_request", guard.llm_request)
    ctx.register_middleware("llm_execution", guard.llm_execution)
    ctx.register_hook("pre_tool_call", guard.pre_tool_call)
    ctx.register_hook("pre_llm_call", guard.pre_llm_call)
    register_cli(ctx)
