# Design: watchdog v1

One plugin directory, stdlib only, three behaviours. Facts it rests on are in
`FINDINGS.md`.

## Layout

```
plugin.yaml            manifest: hooks, middleware, CLI command
__init__.py            register(ctx): wires the pieces below
watchdog/config.py     load settings, defaults
watchdog/ledger.py     SQLite ledger in the plugin data dir (cost rows, alert keys)
watchdog/cost.py       read cost from a provider response; price-table fallback
watchdog/limits.py     per-run and per-day checks; synthetic stop reply
watchdog/jobs.py       read cron/jobs.json + cron/executions.db; find dead jobs
watchdog/alerts.py     deliver: webhook (urllib) or `hermes send --to <target>`
watchdog/prices.json   bundled price table (USD per million tokens)
tests/                 mock endpoint, test webhook, end-to-end tests
```

## Configuration

Plugin settings under `plugins.entries.watchdog.settings` in `config.yaml`
(`ctx.get_config`). The only line a user must write is a limit:

```yaml
plugins:
  entries:
    watchdog:
      settings:
        daily_limit_usd: 5
```

Defaults: `run_limit_usd` = the daily limit; `stuck_after_minutes` = 120;
`alert_webhook` = none; `alert_to` = none (alerts then go to the log and the
current chat if there is one). One of `alert_webhook` or `alert_to: telegram`
is recommended.

## 1. True cost

- `llm_request` middleware: when `base_url` is OpenRouter, add
  `extra_body.usage.include = true` so the provider reports cost.
- `llm_execution` middleware: call `next_call`, then read `response.usage`.
  If it has `cost` (or `model_extra["cost"]`), record that, `source=provider`.
  Otherwise price the tokens from `prices.json` (overridable in settings),
  `source=estimate`; unknown model → a conservative default rate, flagged.
- Row: time, session/run id, cron job id if any, model, tokens, cost, source.
  "Run" = `task_id` of the top-level turn chain (subagents roll up through the
  session id they carry; if not, they count to the day only).
- `hermes watchdog report` prints today's runs.

## 2. Spend limit

Checked in `llm_execution` **before** `next_call`:

- If the run's recorded total ≥ `run_limit_usd` or the day's ≥
  `daily_limit_usd`: do not call the provider. On `chat_completions`, return a
  synthetic final reply ("Stopped by watchdog: run spent $X of $Y limit").
  On other wires, return nothing special (call proceeds) but `pre_tool_call`
  blocks every tool and `pre_llm_call` refuses the next turn.
- The call that crosses the limit fires the alert right away (once per run,
  once per day).

So a runaway loop makes at most one provider call after crossing: zero on
`chat_completions`.

## 3. Dead-job alert

`hermes watchdog check` (also callable in-process from an idle hook) reads the
cron store read-only and raises at most one alert per (job, occurrence):

- **Never started:** `next_run_at` is past by more than a grace (default
  10 min, or the job's own grace) and no execution row exists for that slot.
  Also covers a dead or stale gateway, because the check runs outside it.
- **Died:** an execution row ended `failed`/`unknown`/interrupted, or a
  `running` row whose `fire_claim` heartbeat is older than 5 minutes and whose
  pid is gone.
- **Stuck:** a `running` row older than `stuck_after_minutes`.

Dedup key = `job_id + scheduled_instant (or execution_id) + kind`, stored in
the ledger. The README shows a one-line launchd/systemd timer that runs the
check every 5 minutes.

## Alert delivery

`alerts.send(text)`: POST JSON `{text, kind, job, run, cost}` to
`alert_webhook` if set; run `hermes send --to <alert_to> <text>` if set; always
log. Never raises into Hermes.

## Tests

`tests/mock_llm.py`: an OpenAI-compatible server (`/v1/chat/completions`,
`/v1/models`) that returns scripted replies (a tool call forever, for the
runaway case) and a `usage` block with `cost`. Its `/models` advertises prices
that disagree with the reported cost, so Hermes's estimate differs.
`tests/webhook.py`: records POSTs. Tests run real `hermes chat -q` and
`hermes cron` against a throwaway `HERMES_HOME` with the plugin installed by
`hermes plugins install file://...`.
