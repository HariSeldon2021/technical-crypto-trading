# technical-crypto-trading

Freqtrade-first crypto quant stack for Binance spot/perpetual trading.

## What is implemented

- `uv` managed Python project with pinned lockfile (`uv.lock`)
- Freqtrade config stack: `config.base + config.{spot|futures} + config.{dry|live}`
- Trend-following strategy (`TrendVolumeStrategy` for spot, `TrendVolumeFuturesStrategy` for futures) with:
  - 5m execution + 1h trend filter
  - protections (cooldown, stoploss guard, max drawdown)
  - custom stake sizing (risk + liquidity caps)
  - custom entry/exit price slippage model
- Unified command interface via `uv run task ...`
- Backtest result reporter to DuckDB + Plotly equity chart

## Quick start

1. Install dependencies:

```bash
uv sync
```

2. Download candles (spot):

```bash
uv run task data:download --market spot --timerange 20230101-
```

3. Run backtest:

```bash
uv run task backtest --market spot --strategy TrendVolumeStrategy --timerange 20230101-
```

4. Build analytics report:

```bash
uv run task report:build --strategy TrendVolumeStrategy
```

5. Start dry-run trading:

```bash
uv run task trade --mode dry --market spot --strategy TrendVolumeStrategy
```

6. Start live trading (requires env vars):

```bash
BINANCE_API_KEY=... BINANCE_API_SECRET=... uv run task trade --mode live --market spot --strategy TrendVolumeStrategy
```

For futures, switch to:

```bash
uv run task backtest --market futures --strategy TrendVolumeFuturesStrategy --timerange 20230101-
uv run task trade --mode dry --market futures --strategy TrendVolumeFuturesStrategy
```

## Command contract

- `uv run task data:download`
- `uv run task backtest --market spot|futures --strategy <name>`
- `uv run task trade --mode dry|live --market spot|futures --strategy <name>`
- `uv run task report:build`

## Notes

- Default exchange target is `binance.com`.
- This project uses a realistic but approximate slippage model (not full orderbook replay).
- Add local secret overrides in `configs/config.local.json` (gitignored), or use env vars.
- Run `python scripts/live_preflight_check.py` before the first live launch.
