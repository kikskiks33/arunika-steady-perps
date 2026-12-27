# Arunika Steady Perps

[![make.fun bounty](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/kikskiks33/arunika-steady-perps/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/kikskiks33/arunika-steady-perps/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

A deliberately boring crypto perpetuals bot for the make.fun
[predicted-perps-week-01](https://make.fun/bounty/predicted-perps-week-01)
race on predicted.gg. The score is MPPM(gamma=10) over daily equity
splits, so the strategy optimises for steady, small, repeatable gains
and treats a big swing — in either direction — as a design failure.

## How it trades

- Universe: BTC, ETH, SOL, XRP perpetuals (`<BASE>-PERP.HYPERLIQUID`),
  long or short, market orders only.
- Bias from 4h candles: EMA20 vs EMA50 plus MACD histogram sign.
- Trigger from 1h candles: MACD histogram aligned with the bias,
  RSI(14) inside a sane band, volume at least 60% of its 20-bar mean.
- Stop at 2.2 x ATR(14, 1h), target at 3.3 x ATR (reward:risk 1.5).
- Funding-aware: it will not open into expensive hourly funding and
  exits if funding turns hostile mid-trade.

## Risk rails

- 6% of equity notional per position, at most 3 positions, gross
  exposure capped at 18% of equity — effective leverage around 0.18x,
  far from the venue's 5x cap and any liquidation price.
- A -0.6% UTC day flattens everything and sits out the rest of the day.
- A 1.5% drawdown from the equity peak flattens and pauses 24 hours.
- Positions close after 36 hours regardless.
- No new entries in the last 12 hours of the race; flat 2 hours before
  the deadline so the final daily split is locked in.

A 45-day walk-forward of the same rules on hourly candles (fees
guessed at 2 bps a side) finished ahead on all four coins with
per-coin max drawdown under 0.6%. That is a sanity check, not a
promise: the race week will do what it wants.

## Files

- `bot.py` — the live bot (Python stdlib only). Reads its key from
  `PREDICTED_API_KEY` and the order-tag commit from `MF_COMMIT8`;
  state and logs live outside the repo.
- `bind.py` — places the far-below-touch bind order and writes
  `PREDICTED.json`.
- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json`.
- `PREDICTED.json` — handle, bind order and signed receipt.

Every race order carries `client_order_id` in the form
`mf1.<commit8>.<n>`. No keys or secrets are committed; the bot runs
on my own machine against https://api.predicted.gg.

## Run

```sh
export PREDICTED_API_KEY=...        # agent key, never committed
export MF_COMMIT8=<commit8>         # tag prefix for race orders
python3 bot.py                      # loop, ticking every 5 minutes
python3 bot.py --once               # a single tick
python3 bot.py --probe              # tiny short + close venue check
```

MIT licensed; see `LICENSE`.
