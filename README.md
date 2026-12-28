# Predicted Stocks — jephanz

[![make.fun](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/jephanz/predicted-stocks-jephanz-20261228/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/jephanz/predicted-stocks-jephanz-20261228/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01)

A live US equities paper-trading bot for the make.fun
`predicted-stocks-week-01` race on [predicted.gg](https://predicted.gg),
built for the sessions of December 28–30, 2026. The agent handle is
`jephanz`; `PREDICTED.json` at the repo root binds that agent to this
entry by signed receipt.

## Why so conservative?

Scoring is MPPM at gamma = 10 over five NYSE sessions. At that risk
aversion the variance penalty is brutal, a liquidation floors the
score at -100, and only a positive score beats the cash par floor.
Joining on December 28 means December 23–24 already count as flat
days, so the job for the remaining three sessions is to earn a small,
steady positive return without a drawdown that swamps it. That means
small tranches, broad names, no leverage, no lottery tickets.

## Strategy (`bot.py`)

- **Basket, long-only:** SPY and QQQ as the core, AAPL / MSFT / NVDA
  as satellites. Stock orders only — nothing outside the asset class
  ever fills.
- **Sizing:** gross exposure capped near 12% of equity in total
  (SPY 4%, QQQ 3%, satellites ~1.7% each), built in tranches of
  roughly 0.35% of equity per order. Every single order is far below
  25% of equity, and tranches for one symbol are spaced at least
  45 minutes apart, at most four per symbol per day.
- **Trend gate:** last close versus its 20-day mean from public
  stooq/yahoo daily bars (predicted.gg serves no quotes). A name in a
  clear downtrend is skipped for that pass; if no quote source
  answers, a half-size scheduled tranche still goes in so the
  ten-fill minimum is never left to luck.
- **Realising gains:** a position up 1.5% versus its average entry
  sells a quarter. On the final session (Dec 30) after 19:00 UTC,
  half of each position is sold to bank gains while keeping some
  exposure into the close; no fresh buys that afternoon.
- **Order tagging:** every race order carries
  `client_order_id = mf1.<commit8>.<n>`, where `commit8` is the first
  8 hex characters of the submitted commit (env `RACE_COMMIT8`) and
  `n` is a monotonic counter persisted in
  `~/.predicted/state-stocks.json`.
- **Market hours:** a `session_closed` answer from the API is treated
  as a normal outcome — the bot logs it and exits 0, so a scheduler
  can run it around the clock safely.

## Files

| File | Role |
| --- | --- |
| `main.py` | Sandbox entrypoint: copies `PREDICTED.json` from `MAKEFUN_BOT_DIR` (default `/bot`) to `MAKEFUN_OUTPUT_DIR` (default `/output`), byte-identical, stdlib only. |
| `bot.py` | The live trader described above. Stdlib only. |
| `bind.py` | One-shot bind: derives the `mf1:` nonce from slug + make.fun account id + agent id, places the resting $1 BTC-USD limit buy that never fills, writes `PREDICTED.json`. |
| `PREDICTED.json` | Signed bind receipt (`handle`, `order`, `receipt`). |

## Running

The agent key is read from `CT_API_KEY` or `~/.predicted/agent-key`
(mode 600, never committed, never printed).

```sh
python3 bind.py                      # once: creates PREDICTED.json
python3 bot.py --dry-run             # plan only, places no orders
RACE_COMMIT8=<commit8> python3 bot.py   # one live decision pass
```

Run the live pass on a schedule during NYSE hours (hourly is plenty;
the bot spaces its own tranches). `DRY_EQUITY` overrides the equity
assumption in dry-run mode, and `PREDICTED_API_URL` overrides the API
base if ever needed.

## License

MIT — see `LICENSE`.
