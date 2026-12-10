# nightwatch

For people who leave Hermes Agent running overnight.

- **True cost.** Records what each run actually cost, from the figure the provider puts in its
  response, not from Hermes's price-table estimate.
- **Spend limit.** A dollar limit per run and per day. When a run reaches it, nightwatch refuses
  the next model call before it is sent, and alerts you.
- **Dead-job alert.** One alert when a scheduled job never started, died mid-run, or has been
  running too long. This check runs outside Hermes, so it still works when the gateway is the thing
  that died.

## Why

Hermes's own cost figure comes from a price table. On routes that bill per endpoint (OpenRouter,
most gateways) it under-counts; issues #109976, #152288 and #136583 measured 1.5× to 4.9×. In
our test the mock provider billed **$150 for a 3,007-call runaway loop that Hermes recorded as
$3.31**, and Hermes did not stop it: after 10 minutes it was still going.

## Install

```bash
hermes plugins install armanfatemi/nightwatch --enable
```

Needs Hermes Agent 0.26.1 or newer. No Python dependencies, so
`hermes update` has nothing to remove.

## Configure: one line

```bash
hermes config set plugins.entries.nightwatch.settings.daily_limit_usd 5
```

That is all it needs. With only a daily limit, each run may also spend up to that amount.
Optional settings, same command:

| Setting | Default | Meaning |
|---|---|---|
| `daily_limit_usd` | none (record only) | Stop all runs once today's spend reaches this |
| `run_limit_usd` | the daily limit | Stop one run (one session) once it reaches this |
| `alert_to` | none | A Hermes delivery target: `telegram`, `discord`, `slack:#ops`, ... |
| `alert_webhook` | none | A URL that receives a JSON POST per alert |
| `stuck_after_minutes` | 120 | A scheduled run going longer than this is "stuck" |
| `missed_grace_minutes` | 10 | A job this late with no run "never started" |
| `prices` | bundled table | `{"model": {"input": 3, "output": 15}}` in USD per million tokens |

### Send alerts to a channel Hermes already uses

```bash
hermes config set plugins.entries.nightwatch.settings.alert_to telegram
hermes nightwatch test-alert
```

`alert_to` takes the same targets as a cron job's `--deliver`, and goes out through
`hermes send`, so it uses the bot and home channel you already set up. Or point
`alert_webhook` at anything that takes a JSON POST (ntfy, a Slack incoming webhook relay, n8n).

### Turn on the dead-job check

The check reads Hermes's cron store and needs nothing running. Have your system run it every
five minutes, for example with `crontab -e`:

```
*/5 * * * * /full/path/to/hermes nightwatch check --quiet
```

(`which hermes` gives the path. Add `HERMES_HOME=...` in front if you use a non-default home.)
Each problem is alerted once, not on every check.

## What a stopped runaway looks like

Real output, recorded with `tests/demo_runaway.py`: Hermes Agent at commit `70f9937`, a local mock provider whose model calls a tool forever and bills $0.05 a call, run limit $0.30. The sixth call crosses the limit; the seventh is never sent.

```text
$ hermes config get plugins.entries.nightwatch.settings
alert_webhook: http://127.0.0.1:18190/alerts
daily_limit_usd: 5
run_limit_usd: 0.3

$ hermes chat -q "tidy up my todos"     # the mock model calls a tool forever, $0.05 a call
Query: tidy up my todos
🔧 Routed deferred tool 'todo_list' through 'tool_call'
📋 Plan 1 task(s)
🔧 Routed deferred tool 'todo_list' through 'tool_call'
📋 Plan 1 task(s)
🔧 Routed deferred tool 'todo_list' through 'tool_call'
📋 Plan 1 task(s)
🔧 Routed deferred tool 'todo_list' through 'tool_call'
📋 Plan 1 task(s)
🔧 Routed deferred tool 'todo_list' through 'tool_call'
📋 Plan 1 task(s)
🔧 Routed deferred tool 'todo_list' through 'tool_call'

────────────────────────────────────────
☤ Hermes
Stopped by nightwatch: this run spent $0.30, reaching its limit of $0.30. No further model calls will be made in this run.
────────────────────────────────────────

Resume this session with:
  hermes --resume local-3857d7dfb64041486c577d020bb3dc004cd6385b4e048fb6813f01236d870c64

Session:        local-3857d7dfb64041486c577d020bb3dc004cd6385b4e048fb6813f01236d870c64
Duration:       7s
Messages:       14 (1 user, 12 tool calls)

$ hermes nightwatch report
nightwatch: spend on 2026-12-09 (from the provider's own figures where reported)
  21:23  local-3857d7dfb64041486c         6 calls  $   0.3000  [provider]
  total $0.3000 of $5.00 daily limit

# what the webhook received
{
  "kind": "run_limit",
  "text": "Spend limit reached: this run spent $0.30, reaching its limit of $0.30. Further model calls are refused.",
  "run_spent": 0.3,
  "day_spent": 0.3
}

# calls the mock provider served: 6
```

## Tests

```bash
python -m unittest tests.test_unit -v        # no Hermes needed; this is what CI runs
```

`tests/test_e2e.py` drives a real Hermes Agent against a local mock model (`tests/mock_llm.py`)
and a local webhook; see the docstring in `tests/harness.py` for setup.

## Commands

```
hermes nightwatch report        today's runs, calls and cost, with where each figure came from
hermes nightwatch check         look for jobs that never started, died, or are stuck
hermes nightwatch alerts        alerts already sent
hermes nightwatch test-alert    send a test alert
```

## What it touches

Everything nightwatch reads, writes, runs or sends. Nothing else, and no telemetry.

- **Writes** only its own ledger, `plugin-data/nightwatch/ledger.db` in the Hermes home: one row
  per model call (time, session id, cron job name, model, provider, token counts, cost) and one row
  per alert sent.
- **Reads, outside its own data**, only when `hermes nightwatch check` runs:
  `cron/jobs.json` and `cron/executions.db` (opened read-only), and `config.yaml` for its own
  settings when Hermes is not running. It never reads `.env`, `auth.json` or any credentials.
- **Checks processes.** For a run marked as running, it asks the operating system whether that
  process id is still alive (signal 0, which sends nothing to the process).
- **Changes OpenRouter requests.** On calls to `openrouter.ai` it adds `usage: {include: true}`
  to the request, so the response carries the real cost. It changes no other request.
- **Refuses model and tool calls** once a limit you set is reached. With no limit set it only
  records.
- **Runs one command:** `hermes send --to <alert_to> "<alert text>"`, only when you set
  `alert_to`. It runs in the background and goes through your existing Hermes delivery setup.
- **Makes one kind of network call:** a JSON POST of the alert to `alert_webhook`, only when you
  set it (5 second timeout).
- **Starts no background process.** The dead-job check runs when your system's scheduler calls it.

## What it cannot see or stop

Read this before relying on it.

- **The cost is only as true as the provider's response.** When the response carries a cost
  (OpenRouter, which nightwatch asks for it, and gateways that report `usage.cost`), that figure is
  used. Otherwise nightwatch prices tokens from a bundled table (list prices, may be out of date;
  override with `prices`), and an unknown model on a paid endpoint is priced high ($15 / $75 per
  million) so the limit errs towards stopping. `hermes nightwatch report` shows the source of
  every figure: `provider`, `estimate`, `estimate:default` or `local` (localhost, counted as free).
- **The limit is checked between calls.** A call's cost is known only after it returns, so the
  call that crosses the limit completes; the next one is refused. One expensive call can overshoot.
- **A hard stop works only on OpenAI-compatible chat endpoints** (`chat_completions`: OpenRouter,
  OpenAI, most gateways and local servers). On the Anthropic, Codex Responses and Bedrock wires,
  nightwatch cannot fake a final reply, so it blocks every tool call and refuses the next turn
  instead, and alerts at once; the model may still make a call or two to wind up.
- **The Codex app-server runtime is not covered.** Its turns run inside the Codex process and
  bypass the plugin interface. Hermes reports usage there once per turn, after the fact.
- **Auxiliary calls are not counted** (titling, compression, vision, mixture-of-agents
  reference calls). They use a separate path. Their cost is real and is missing from the total.
- **A "run" is one Hermes session**: one cron execution, one `hermes chat -q`, or one chat until
  `/new`. Subagents spawned with `delegate_task` count towards the day; whether they count
  towards their parent's run limit is not verified.
- **Parallel runs can overshoot together.** Two runs that each check the ledger before either
  records its call can both go ahead. The overshoot is at most one call per run in flight.
- **If its ledger cannot be read and a limit is set, nightwatch refuses model calls** (fails
  closed) and alerts. A cap that silently lifts itself is worse than none.
- **Dead-job alerts need the check to run.** If nothing calls `hermes nightwatch check`, there
  is no "never started" alert. Failed runs that end with an error are left to Hermes's own failure
  notices, which already exist; nightwatch covers the cases those miss (gateway down, process
  killed, run busy for hours).
- **The `hermes nightwatch` commands need the default plugin mode.** Under
  `plugins.isolation: host`, Hermes does not add plugin commands, so `report`, `check`, `alerts`
  and `test-alert` are missing and the dead-job check cannot run. The spend limit is untested in that mode.
- **A slot Hermes skipped while still advancing the schedule** (issue #134858) is caught only if
  the job's next due time also passes with no run.
