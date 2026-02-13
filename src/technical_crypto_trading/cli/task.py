"""Task runner for freqtrade-first workflow."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from technical_crypto_trading.paths import BACKTEST_RESULTS_DIR, CONFIG_DIR, DB_PATH
from technical_crypto_trading.reporting.backtest_report import build_report

PAIR_WHITELIST_SPOT = [
    "BTC/USDT",
    "ETH/USDT",
    "BNB/USDT",
    "SOL/USDT",
    "XRP/USDT",
    "DOGE/USDT",
    "ADA/USDT",
    "AVAX/USDT",
    "LINK/USDT",
    "LTC/USDT",
    "TRX/USDT",
    "DOT/USDT",
]

PAIR_WHITELIST_FUTURES = [
    "BTC/USDT:USDT",
    "ETH/USDT:USDT",
    "BNB/USDT:USDT",
    "SOL/USDT:USDT",
    "XRP/USDT:USDT",
    "DOGE/USDT:USDT",
    "ADA/USDT:USDT",
    "AVAX/USDT:USDT",
    "LINK/USDT:USDT",
    "LTC/USDT:USDT",
    "TRX/USDT:USDT",
    "DOT/USDT:USDT",
]


@dataclass(frozen=True)
class RuntimeConfig:
    """Resolved config stack for a freqtrade command."""

    files: list[Path]


def _config_path(name: str) -> Path:
    path = CONFIG_DIR / name
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    return path


def _resolve_config_stack(market: str, mode: str) -> RuntimeConfig:
    stack = [
        _config_path("config.base.json"),
        _config_path(f"config.{market}.json"),
        _config_path(f"config.{mode}.json"),
    ]

    local_override = CONFIG_DIR / "config.local.json"
    if local_override.exists():
        stack.append(local_override)

    return RuntimeConfig(files=stack)


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Environment variable {name} must be set.")
    return value


def _build_secret_override(mode: str) -> Path | None:
    override: dict[str, object] = {}

    exchange_override: dict[str, str] = {}
    api_key = os.getenv("BINANCE_API_KEY", "").strip()
    api_secret = os.getenv("BINANCE_API_SECRET", "").strip()

    if mode == "live":
        api_key = _required_env("BINANCE_API_KEY")
        api_secret = _required_env("BINANCE_API_SECRET")

    if api_key:
        exchange_override["key"] = api_key
    if api_secret:
        exchange_override["secret"] = api_secret

    if exchange_override:
        override["exchange"] = exchange_override

    api_server_override: dict[str, str] = {}
    for env_key, config_key in (
        ("FREQTRADE_API_USERNAME", "username"),
        ("FREQTRADE_API_PASSWORD", "password"),
        ("FREQTRADE_JWT_SECRET", "jwt_secret_key"),
        ("FREQTRADE_WS_TOKEN", "ws_token"),
    ):
        value = os.getenv(env_key, "").strip()
        if value:
            api_server_override[config_key] = value

    if api_server_override:
        override["api_server"] = api_server_override

    if not override:
        return None

    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".json", encoding="utf-8") as tmp:
        json.dump(override, tmp, indent=2)
        tmp.write("\n")
        return Path(tmp.name)


def _run(command: list[str]) -> None:
    print("[task]", " ".join(command))
    subprocess.run(command, check=True)


def _run_freqtrade(base_args: list[str], config_files: list[Path], mode: str) -> None:
    secret_override = _build_secret_override(mode)
    command = ["freqtrade", *base_args]
    for config in config_files:
        command.extend(["--config", str(config)])

    if secret_override:
        command.extend(["--config", str(secret_override)])

    try:
        _run(command)
    finally:
        if secret_override and secret_override.exists():
            secret_override.unlink()


def _download_data(args: argparse.Namespace) -> None:
    config = _resolve_config_stack(args.market, mode="dry")
    pairs = PAIR_WHITELIST_SPOT if args.market == "spot" else PAIR_WHITELIST_FUTURES

    command = [
        "download-data",
        "--exchange",
        "binance",
        "--timeframes",
        *args.timeframes,
        "--timerange",
        args.timerange,
        "--pairs",
        *pairs,
    ]
    _run_freqtrade(command, config.files[:2], mode="dry")


def _backtest(args: argparse.Namespace) -> None:
    config = _resolve_config_stack(args.market, mode="dry")
    BACKTEST_RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    command = [
        "backtesting",
        "--strategy",
        args.strategy,
        "--timerange",
        args.timerange,
        "--timeframe-detail",
        args.timeframe_detail,
        "--export",
        "trades",
    ]
    _run_freqtrade(command, config.files, mode="dry")

    latest_result_file = BACKTEST_RESULTS_DIR / ".last_result.json"
    latest_artifact = None
    if latest_result_file.exists():
        with latest_result_file.open("r", encoding="utf-8") as handle:
            latest = json.load(handle)
            artifact_name = latest.get("latest_backtest")
            if artifact_name:
                latest_artifact = BACKTEST_RESULTS_DIR / artifact_name

    if latest_artifact:
        print(f"[task] backtest export: {latest_artifact}")


def _trade(args: argparse.Namespace) -> None:
    config = _resolve_config_stack(args.market, mode=args.mode)

    db_path = args.db_path
    if not db_path:
        db_path = f"sqlite:///user_data/tradesv3.{args.market}.{args.mode}.sqlite"

    command = [
        "trade",
        "--strategy",
        args.strategy,
        "--db-url",
        db_path,
    ]

    _run_freqtrade(command, config.files, mode=args.mode)


def _build_backtest_report(args: argparse.Namespace) -> None:
    source_file = Path(args.backtest_file) if args.backtest_file else None
    strategy_name = args.strategy or None
    run_id = args.run_id or None
    artifacts = build_report(
        backtest_file=source_file,
        strategy_name=strategy_name,
        run_id=run_id,
        db_path=Path(args.db_path) if args.db_path else DB_PATH,
    )
    print(f"[task] run_id: {artifacts.run_id}")
    print(f"[task] metrics db: {artifacts.db_path}")
    if artifacts.equity_chart_path:
        print(f"[task] equity chart: {artifacts.equity_chart_path}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Technical crypto trading task runner.")
    sub = parser.add_subparsers(dest="command", required=True)

    cmd_download = sub.add_parser("data:download", help="Download Binance OHLCV candles.")
    cmd_download.add_argument("--market", choices=["spot", "futures"], default="spot")
    cmd_download.add_argument("--timerange", default="20230101-")
    cmd_download.add_argument("--timeframes", nargs="+", default=["5m", "1h", "1m"])
    cmd_download.set_defaults(func=_download_data)

    cmd_backtest = sub.add_parser("backtest", help="Run freqtrade backtesting.")
    cmd_backtest.add_argument("--market", choices=["spot", "futures"], default="spot")
    cmd_backtest.add_argument("--strategy", required=True)
    cmd_backtest.add_argument("--timerange", default="20230101-")
    cmd_backtest.add_argument("--timeframe-detail", default="1m")
    cmd_backtest.set_defaults(func=_backtest)

    cmd_trade = sub.add_parser("trade", help="Run freqtrade dry-run or live trading.")
    cmd_trade.add_argument("--mode", choices=["dry", "live"], default="dry")
    cmd_trade.add_argument("--market", choices=["spot", "futures"], default="spot")
    cmd_trade.add_argument("--strategy", required=True)
    cmd_trade.add_argument("--db-path", default="")
    cmd_trade.set_defaults(func=_trade)

    cmd_report = sub.add_parser("report:build", help="Build DuckDB and Plotly report artifacts.")
    cmd_report.add_argument("--backtest-file", default="")
    cmd_report.add_argument("--strategy", default="")
    cmd_report.add_argument("--run-id", default="")
    cmd_report.add_argument("--db-path", default="")
    cmd_report.set_defaults(func=_build_backtest_report)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    try:
        args.func(args)
    except (FileNotFoundError, RuntimeError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"[task] error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
