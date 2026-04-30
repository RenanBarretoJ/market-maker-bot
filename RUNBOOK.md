# Runbook — 7-day dry-run

This is the operator playbook for letting the bot accumulate evidence
before any decision about live capital. **Default mode is `dry_run`**
and it is protected by a 4-lock fail-safe (see "Safety architecture"
below) — the bot cannot send real orders unless every lock is armed.

---

## 0. After pulling from GitHub

Run once, in order:

```bash
# 1. Make sure you're on the right branch
git status
git pull

# 2. Install/refresh deps if anything in pyproject.toml moved
pip install -r requirements.txt        # or your usual install command

# 3. Smoke test — must pass green before going further
python -m pytest -q
# expected: 137+ passed
```

If pytest fails, **do not start the bot**. Open the failures and fix
before running anything that writes to `data/market_maker.db`.

---

## 1. Start the 7-day dry-run

The bot runs in foreground. Open a terminal you can leave alive
(Windows: do NOT close the console; use Task Scheduler or just keep the
window open).

```bash
python bot/main.py
```

What you should see in the first 30 seconds:

```
══════════════════════════════════════════════════════
  MARKET MAKER BOT — DRY-RUN (sem ordens reais)
  yaml=dry_run env=dry_run flag=False ack=False
  missing=['env', 'flag_file', 'ack']
  Mercados: <list of polymarket ids>
  Capital configurado: $500
══════════════════════════════════════════════════════
... | INFO     | bot.main | dashboard up → http://127.0.0.1:8080
... | INFO     | bot.main | position tracker rehydrated from N trades
... | INFO     | bot.execution.reconciler | reconciler started ...
... | INFO     | bot.execution.quote_manager | quote_manager start: <market> ...
... | INFO     | bot.main | bot ready — N quote loops active ...
```

Open the dashboard at http://127.0.0.1:8080 anytime to see live
state. It does not need a separate process; the bot embeds it.

To stop: `Ctrl+C`. Shutdown is graceful — it cancels open orders,
flushes the DB, and stops Telegram/sync.

### What "dry-run" actually exercises

The dry-run uses the **same execution pipeline** as live:

* Every quote goes through `OrderRouter.place_two_sided` and is
  journaled in `order_intents` with `mode='dry_run'`.
* Simulated fills go through `FillBookkeeper.record_fill` — the exact
  routine the live reconciler uses for real broker fills.
* Markouts are computed against real Polymarket book mid (the WS feed
  is real even in dry-run; only order submission is faked).

So: 7 days of dry-run is ~95% of a real live test, minus the actual
broker call.

---

## 2. Daily checks (≤ 2 minutes)

Once a day, glance at:

```bash
python scripts/weekly_summary.py --days 1
```

The "VERDICT" line at the bottom is the only thing you need to look at.

Watch out for any of these:

| Signal | Meaning | Action |
|--------|---------|--------|
| `unknown` intents > 0 (not draining) | Reconciler not resolving submission failures | Check console log for `reconciler` errors |
| `cancel_pending` intents > 0 (not draining) | Broker not acking cancels | Same — check log |
| `kill switch LATCHED` | A risk limit was breached | See section 4 |
| `negative 60s markout on: <markets>` | We're toxic flow on those markets | Note them; if persistent at day 7, drop them from `config.yaml` |

Daily PnL on dry-run is reported in the dashboard and via the
`STATUS 30s` log lines.

---

## 3. End-of-week (day 7)

```bash
python scripts/weekly_summary.py --days 7
```

You'll see:

* `TRADES` — total fills booked + simulated PnL
* `ORDER INTENTS BY STATE` — should be mostly `cancelled` and `filled`,
  zero `unknown`/`cancel_pending`
* `MARKOUTS` — the alpha signal (per market × per horizon)
* `VERDICT` — auto-flag of issues

### Decision tree

**A. Markout 60s ≥ 0 in ALL markets, no `unknown`/`cancel_pending`:**
You have evidence of non-toxic flow. Do *not* go live yet — you still
need a calibrated `model_prob` (otherwise the EV gate blocks 100% of
live orders by design). Next step: train a probability calibration
(Platt or isotonic) on the last 7 days of fills. Tracked as P2.2.

**B. Markout 60s < 0 in > 50% of markets:**
The strategy is the toxic side. Going live with this would lose money
deterministically. **Do not go live.** Either:
- prune the bad markets from `config.yaml` and run another 7 days, or
- rethink the signal layer (book-imbalance feature, vol regime filter).

**C. Mixed — 1-2 markets positive, rest negative:**
Restrict `config.yaml` to the positive ones. Run another 7 days as
confirmation. If still positive: proceed to model_prob calibration.

**D. `unknown` or `cancel_pending` rows older than 1h:**
The reconciler isn't draining open intents. This is an infra bug, not
a strategy issue. Investigate before extending the window — these will
become real money issues the moment the bot goes live.

---

## 4. If the kill switch trips

The bot stops quoting and persists the latch. You'll see in the log:

```
CRITICAL | bot.risk.kill_switch | KILL SWITCH TRIPPED: <reason>
```

The latch survives restart **on purpose**. To clear it (after you've
investigated the cause):

```bash
# 1. Stop the bot (Ctrl+C)
# 2. See what it tripped on (dry run — does NOT clear)
python scripts/kill_switch_reset.py
# 3. Clear it explicitly with an audit reason
python scripts/kill_switch_reset.py --force --reason "investigated: <what you did>"
# 4. Restart the bot
python bot/main.py
```

Reasons that warrant kill-switch trips during dry-run:
- `daily_loss=...` — simulated PnL hit the floor; if this happens often,
  `max_daily_loss` is too tight or the strategy is broken.
- `position_divergence_<market>` — only fires in live (NullBrokerAdapter
  reports nothing in dry-run, so no divergence checks active).

---

## 5. Going live (NOT NOW — read this section after 7-day evaluation)

When you decide to go live, you must arm **all four** locks:

1. `config.yaml` → `bot.mode: live`
2. Set env: `BOT_EXECUTION_MODE=live`
3. Create the flag file: `touch data/LIVE_ENABLED` (or `type nul > data\LIVE_ENABLED` on Windows)
4. Set env: `BOT_LIVE_ACK=I_UNDERSTAND_REAL_MONEY_WILL_BE_AT_RISK`

Missing any → `is_live_mode()` returns False → bot stays in dry-run.

You also need:
- A calibrated `model_prob_provider` wired in (currently None → EV gate
  blocks 100% of orders in live, by design).
- Real credentials for the platform you want (`POLYMARKET_*` or
  `KALSHI_*` in `.env`).
- The live broker adapter implemented (`OrderRouter._submit_live` /
  `_submit_live_cancel`) — currently raises `NotImplementedError`.

In short: **the system is intentionally locked from live until you
implement those three things AND prove alpha in dry-run first.**

---

## 6. Safety architecture (one-page)

| Concern | Defense |
|---------|---------|
| Live "by accident" | 4-lock: yaml + env var + flag file + ack string |
| Order duplicated by retry | Deterministic `client_order_id`, journaled before submit, UNIQUE INDEX |
| Lost submission ack | Intent stays in `unknown`; reconciler chases broker truth |
| Lost cancel ack | Intent stays in `cancel_pending`; order kept in `_open` |
| Position drifts vs broker | Reconciler compares; trips kill switch on diff > tol |
| Bad rounding → broker rejection | `OrderRouter` snaps to per-market tick before clordid |
| State lost on restart | Trades replay reconstructs ledger; kill-switch latch persists |
| Trading without edge | EV gate blocks live orders with `model_prob=None` |
| Secrets in logs | `_SecretFilter` redacts `ENV.values()` substrings ≥ 8 chars |

All paths covered by tests in `tests/` (137 tests, run with
`python -m pytest`).

---

## 7. File map (where to look when something breaks)

| Question | Where |
|----------|-------|
| Why is mode dry_run / why isn't live arming? | [bot/config.py:165-177](bot/config.py#L165-L177) (`is_live_mode`, `mode_diagnostic`) |
| Why was an order journaled / not journaled? | [bot/execution/order_router.py:142-164](bot/execution/order_router.py#L142-L164) |
| Why was an EV gate decision made? | [bot/risk/ev_gate.py](bot/risk/ev_gate.py) (rich `EvDecision` audit fields) |
| Why didn't a cancel land? | [bot/execution/order_router.py:331-405](bot/execution/order_router.py#L331-L405) |
| What's open and unresolved? | `python scripts/weekly_summary.py` then ORDER INTENTS BY STATE |
| Why was kill switch tripped? | `risk_events` table + `bot_state.kill_switch` |
| Did sim and live use the same path? | [bot/execution/fill_bookkeeper.py](bot/execution/fill_bookkeeper.py) — both paths converge here |

---

## 8. Quick reference — commands

```bash
# start (foreground, leave running)
python bot/main.py

# health snapshot (any time)
python scripts/weekly_summary.py
python scripts/weekly_summary.py --days 1

# legacy markout-only report
python scripts/markout_report.py

# clear a tripped kill switch (bot stopped)
python scripts/kill_switch_reset.py             # dry: shows state, doesn't clear
python scripts/kill_switch_reset.py --force --reason "<why>"

# tests
python -m pytest -q
```
