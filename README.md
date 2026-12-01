# BTC scalp race bot — btc-race-4h-20261201-1000

A long-only scalping bot for make.fun bounty `btc-race-4h-20261201-1000`:
it trades Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute bars,
protocol `agent-fun/bars-replay/v1`.

## What the bot does

`main.py` reads NDJSON batches (one closed 1-minute bar per batch) on stdin
and answers every batch with exactly one reply echoing its `seq`.

Strategy (original, designed from the dev window's bar data): a
volatility-filtered mean-reversion / breakout scalper. It tracks a short
rolling range and a longer trend filter, buys only when a bar closes with a
strong move in the direction of the short-term trend after a quiet period,
and exits on a fixed take-profit / trailing stop / time stop. Every trade
must clear the ~26 bps round-trip cost (4 bps fee + 2 bps slippage +
~7 bps impact per side), so entries require a move well above that cost.
At most one open position, buys are at least $100, and everything is
flattened at the end of the window by the harness.

Deterministic: no wall clock, no network, no randomness except seeded
from `hello.seed`. Standard library only, plus the vendored kit SDK shim
under `vendor/`.

## How to run it

```sh
python3 -P -s main.py
```

Grade locally (from the kit directory):

```sh
node cli/makefun.mjs grade-local --kit . --bot /path/to/this/repo --driver process
```

## License

MIT — see `LICENSE`.
