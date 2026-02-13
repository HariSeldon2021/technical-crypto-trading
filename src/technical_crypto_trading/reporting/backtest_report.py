"""Build DuckDB + Plotly reports from freqtrade backtest exports."""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import plotly.express as px

from technical_crypto_trading.paths import BACKTEST_RESULTS_DIR, DB_PATH, REPORTS_DIR


@dataclass(frozen=True)
class ReportArtifacts:
    """Output paths produced by report building."""

    run_id: str
    db_path: Path
    equity_chart_path: Path | None


def _load_payload(backtest_file: Path) -> dict[str, Any]:
    if backtest_file.suffix == ".zip":
        with zipfile.ZipFile(backtest_file) as archive:
            for member in archive.namelist():
                if not member.endswith(".json") or member.endswith("_config.json"):
                    continue
                payload = json.loads(archive.read(member))
                if isinstance(payload, dict):
                    return payload
        raise ValueError(f"No valid backtest payload JSON found in archive: {backtest_file}")

    with backtest_file.open("r", encoding="utf-8") as handle:
        data = json.load(handle)

    if not isinstance(data, dict):
        raise ValueError("Expected backtest export to be a JSON object.")
    return data


def _select_strategy(
    payload: dict[str, Any], strategy_name: str | None
) -> tuple[str, dict[str, Any]]:
    strategy_map = payload.get("strategy")

    if not isinstance(strategy_map, dict) or not strategy_map:
        if strategy_name:
            return strategy_name, payload
        return "unknown", payload

    if strategy_name:
        selected = strategy_map.get(strategy_name)
        if not isinstance(selected, dict):
            available = ", ".join(sorted(strategy_map.keys()))
            raise ValueError(
                f"Strategy {strategy_name} not found in backtest export. Available: {available}"
            )
        return strategy_name, selected

    first_name = next(iter(strategy_map))
    selected = strategy_map[first_name]
    if not isinstance(selected, dict):
        raise ValueError("Backtest strategy payload has unsupported format.")
    return first_name, selected


def _extract_trades(strategy_payload: dict[str, Any]) -> pd.DataFrame:
    trades = strategy_payload.get("trades")
    if not isinstance(trades, list) or not trades:
        return pd.DataFrame()

    frame = pd.DataFrame(trades)
    for column in ("open_date", "close_date"):
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], utc=True, errors="coerce")
    return frame


def _extract_equity(strategy_payload: dict[str, Any], initial_balance: float) -> pd.DataFrame:
    daily_profit = strategy_payload.get("daily_profit")
    if not isinstance(daily_profit, list) or not daily_profit:
        return pd.DataFrame()

    frame = pd.DataFrame(daily_profit)

    if set(frame.columns) >= {"date", "profit_abs"}:
        frame = frame[["date", "profit_abs"]]
    elif frame.shape[1] >= 2:
        frame = frame.iloc[:, :2]
        frame.columns = ["date", "profit_abs"]
    else:
        return pd.DataFrame()

    frame["date"] = pd.to_datetime(frame["date"], utc=True, errors="coerce")
    frame["profit_abs"] = pd.to_numeric(frame["profit_abs"], errors="coerce").fillna(0.0)
    frame["equity"] = initial_balance + frame["profit_abs"].cumsum()
    return frame


def _extract_metrics(strategy_payload: dict[str, Any]) -> pd.DataFrame:
    supported = {
        "total_trades": strategy_payload.get("total_trades"),
        "profit_total": strategy_payload.get("profit_total"),
        "profit_total_abs": strategy_payload.get("profit_total_abs"),
        "cagr": strategy_payload.get("cagr"),
        "sharpe": strategy_payload.get("sharpe"),
        "sortino": strategy_payload.get("sortino"),
        "calmar": strategy_payload.get("calmar"),
        "max_drawdown": strategy_payload.get("max_drawdown"),
        "winrate": strategy_payload.get("winrate"),
        "expectancy": strategy_payload.get("expectancy"),
        "avg_trade_duration": strategy_payload.get("avg_trade_duration"),
    }

    rows = [
        {"metric": key, "value": float(value)}
        for key, value in supported.items()
        if isinstance(value, int | float)
    ]
    return pd.DataFrame(rows)


def _extract_slippage_stats(trades: pd.DataFrame) -> pd.DataFrame:
    if trades.empty:
        return pd.DataFrame(columns=["pair", "trades", "avg_proxy_bps", "p95_proxy_bps"])

    frame = trades.copy()

    if {"open_rate", "open_rate_requested"}.issubset(frame.columns):
        requested = frame["open_rate_requested"].replace(0, pd.NA)
        frame["entry_proxy_bps"] = ((frame["open_rate"] - requested).abs() / requested) * 10_000
    else:
        frame["entry_proxy_bps"] = pd.NA

    if {"close_rate", "close_rate_requested"}.issubset(frame.columns):
        requested = frame["close_rate_requested"].replace(0, pd.NA)
        frame["exit_proxy_bps"] = ((frame["close_rate"] - requested).abs() / requested) * 10_000
    else:
        frame["exit_proxy_bps"] = pd.NA

    frame["proxy_bps"] = frame[["entry_proxy_bps", "exit_proxy_bps"]].mean(axis=1)

    grouped = (
        frame.groupby("pair", dropna=False)
        .agg(
            trades=("pair", "size"),
            avg_proxy_bps=("proxy_bps", "mean"),
            p95_proxy_bps=("proxy_bps", lambda values: values.quantile(0.95)),
        )
        .reset_index()
    )
    return grouped


def _latest_backtest_file(backtest_dir: Path) -> Path:
    candidates = sorted(backtest_dir.glob("*.zip"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        candidates = sorted(
            [
                path
                for path in backtest_dir.glob("*.json")
                if path.name != ".last_result.json" and not path.name.endswith(".meta.json")
            ],
            key=lambda path: path.stat().st_mtime,
        )
    if not candidates:
        raise FileNotFoundError(f"No backtest result files found in {backtest_dir}")
    return candidates[-1]


def _write_tables(
    db_path: Path,
    run_id: str,
    strategy_name: str,
    source_file: Path,
    trades: pd.DataFrame,
    equity: pd.DataFrame,
    metrics: pd.DataFrame,
    slippage_stats: pd.DataFrame,
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(str(db_path))

    connection.execute(
        """
        create table if not exists runs (
            run_id varchar,
            created_at timestamp,
            strategy varchar,
            source_file varchar,
            total_trades bigint,
            profit_total_abs double,
            cagr double,
            max_drawdown double
        )
        """
    )
    connection.execute(
        """
        create table if not exists trades (
            run_id varchar,
            pair varchar,
            open_date timestamp,
            close_date timestamp,
            is_short boolean,
            stake_amount double,
            amount double,
            open_rate double,
            close_rate double,
            profit_abs double,
            profit_ratio double,
            enter_tag varchar,
            exit_reason varchar,
            trade_duration bigint
        )
        """
    )
    connection.execute(
        """
        create table if not exists equity (
            run_id varchar,
            date timestamp,
            profit_abs double,
            equity double
        )
        """
    )
    connection.execute(
        """
        create table if not exists metrics (
            run_id varchar,
            metric varchar,
            value double
        )
        """
    )
    connection.execute(
        """
        create table if not exists slippage_stats (
            run_id varchar,
            pair varchar,
            trades bigint,
            avg_proxy_bps double,
            p95_proxy_bps double
        )
        """
    )

    connection.execute("delete from runs where run_id = ?", [run_id])
    connection.execute("delete from trades where run_id = ?", [run_id])
    connection.execute("delete from equity where run_id = ?", [run_id])
    connection.execute("delete from metrics where run_id = ?", [run_id])
    connection.execute("delete from slippage_stats where run_id = ?", [run_id])

    metrics_lookup = (
        {row["metric"]: row["value"] for _, row in metrics.iterrows()} if not metrics.empty else {}
    )
    run_row = pd.DataFrame(
        [
            {
                "run_id": run_id,
                "created_at": datetime.now(tz=UTC).replace(tzinfo=None),
                "strategy": strategy_name,
                "source_file": str(source_file),
                "total_trades": int(metrics_lookup.get("total_trades", len(trades))),
                "profit_total_abs": float(metrics_lookup.get("profit_total_abs", 0.0)),
                "cagr": float(metrics_lookup.get("cagr", 0.0)),
                "max_drawdown": float(metrics_lookup.get("max_drawdown", 0.0)),
            }
        ]
    )

    connection.register("runs_tmp", run_row)
    connection.execute("insert into runs select * from runs_tmp")

    if not trades.empty:
        trade_subset = trades.copy()
        for source, target in (
            ("close_profit_abs", "profit_abs"),
            ("close_profit", "profit_ratio"),
            ("open_trade_value", "stake_amount"),
        ):
            if source in trade_subset and target not in trade_subset:
                trade_subset[target] = trade_subset[source]

        for column in (
            "pair",
            "open_date",
            "close_date",
            "is_short",
            "stake_amount",
            "amount",
            "open_rate",
            "close_rate",
            "profit_abs",
            "profit_ratio",
            "enter_tag",
            "exit_reason",
            "trade_duration",
        ):
            if column not in trade_subset:
                trade_subset[column] = pd.NA

        trade_subset.insert(0, "run_id", run_id)
        trade_subset = trade_subset[
            [
                "run_id",
                "pair",
                "open_date",
                "close_date",
                "is_short",
                "stake_amount",
                "amount",
                "open_rate",
                "close_rate",
                "profit_abs",
                "profit_ratio",
                "enter_tag",
                "exit_reason",
                "trade_duration",
            ]
        ]
        connection.register("trades_tmp", trade_subset)
        connection.execute("insert into trades select * from trades_tmp")

    if not equity.empty:
        equity_subset = equity.copy()
        equity_subset.insert(0, "run_id", run_id)
        connection.register("equity_tmp", equity_subset[["run_id", "date", "profit_abs", "equity"]])
        connection.execute("insert into equity select * from equity_tmp")

    if not metrics.empty:
        metrics_subset = metrics.copy()
        metrics_subset.insert(0, "run_id", run_id)
        connection.register("metrics_tmp", metrics_subset[["run_id", "metric", "value"]])
        connection.execute("insert into metrics select * from metrics_tmp")

    if not slippage_stats.empty:
        slippage_subset = slippage_stats.copy()
        slippage_subset.insert(0, "run_id", run_id)
        connection.register(
            "slippage_tmp",
            slippage_subset[["run_id", "pair", "trades", "avg_proxy_bps", "p95_proxy_bps"]],
        )
        connection.execute("insert into slippage_stats select * from slippage_tmp")

    connection.close()


def _write_equity_chart(run_id: str, strategy_name: str, equity: pd.DataFrame) -> Path | None:
    if equity.empty:
        return None

    run_dir = REPORTS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    figure = px.line(
        equity,
        x="date",
        y="equity",
        title=f"{strategy_name} Equity Curve",
        labels={"date": "Date", "equity": "Equity"},
    )
    output_path = run_dir / "equity_curve.html"
    figure.write_html(output_path, include_plotlyjs="cdn")
    return output_path


def build_report(
    backtest_file: Path | None = None,
    strategy_name: str | None = None,
    run_id: str | None = None,
    db_path: Path = DB_PATH,
) -> ReportArtifacts:
    """Build a report from the latest (or specified) freqtrade backtest file."""

    selected_file = backtest_file or _latest_backtest_file(BACKTEST_RESULTS_DIR)

    payload = _load_payload(selected_file)
    selected_strategy, strategy_payload = _select_strategy(payload, strategy_name)

    if run_id is None:
        timestamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
        run_id = f"{selected_strategy}-{timestamp}"

    trades = _extract_trades(strategy_payload)

    initial_balance = float(strategy_payload.get("starting_balance", 0.0))
    equity = _extract_equity(strategy_payload, initial_balance=initial_balance)
    metrics = _extract_metrics(strategy_payload)
    slippage_stats = _extract_slippage_stats(trades)

    _write_tables(
        db_path=db_path,
        run_id=run_id,
        strategy_name=selected_strategy,
        source_file=selected_file,
        trades=trades,
        equity=equity,
        metrics=metrics,
        slippage_stats=slippage_stats,
    )
    chart_path = _write_equity_chart(run_id=run_id, strategy_name=selected_strategy, equity=equity)

    return ReportArtifacts(run_id=run_id, db_path=db_path, equity_chart_path=chart_path)
