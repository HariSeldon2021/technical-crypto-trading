import json
import zipfile
from pathlib import Path

import duckdb

from technical_crypto_trading.reporting.backtest_report import build_report


def test_build_report_writes_duckdb(tmp_path: Path) -> None:
    backtest_file = tmp_path / "backtest.json"
    payload = {
        "strategy": {
            "TrendVolumeStrategy": {
                "starting_balance": 1000,
                "daily_profit": [
                    {"date": "2025-01-01", "profit_abs": 10},
                    {"date": "2025-01-02", "profit_abs": -5},
                ],
                "trades": [
                    {
                        "pair": "BTC/USDT",
                        "open_date": "2025-01-01T00:00:00Z",
                        "close_date": "2025-01-01T01:00:00Z",
                        "is_short": False,
                        "amount": 0.01,
                        "open_rate": 100,
                        "close_rate": 102,
                        "close_profit_abs": 2,
                        "close_profit": 0.02,
                        "trade_duration": 60,
                    }
                ],
                "total_trades": 1,
                "profit_total_abs": 2,
                "cagr": 0.12,
                "max_drawdown": 0.04,
            }
        }
    }

    backtest_file.write_text(json.dumps(payload), encoding="utf-8")
    db_path = tmp_path / "metrics.duckdb"

    artifacts = build_report(backtest_file=backtest_file, db_path=db_path, run_id="unit-run")

    assert artifacts.db_path == db_path
    assert artifacts.run_id == "unit-run"
    assert db_path.exists()

    con = duckdb.connect(str(db_path))
    runs = con.execute("select count(*) from runs where run_id = ?", ["unit-run"]).fetchone()[0]
    trades = con.execute("select count(*) from trades where run_id = ?", ["unit-run"]).fetchone()[0]
    equity = con.execute("select count(*) from equity where run_id = ?", ["unit-run"]).fetchone()[0]
    con.close()

    assert runs == 1
    assert trades == 1
    assert equity == 2


def test_build_report_supports_zip_payload(tmp_path: Path) -> None:
    payload = {
        "strategy": {
            "TrendVolumeStrategy": {
                "starting_balance": 1000,
                "daily_profit": [{"date": "2025-01-01", "profit_abs": 5}],
                "trades": [],
                "total_trades": 0,
                "profit_total_abs": 0,
                "cagr": 0.0,
                "max_drawdown": 0.0,
            }
        }
    }
    zip_path = tmp_path / "backtest.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("backtest-result.json", json.dumps(payload))
        archive.writestr("backtest-result_config.json", json.dumps({"dummy": True}))

    db_path = tmp_path / "metrics.duckdb"
    artifacts = build_report(backtest_file=zip_path, db_path=db_path, run_id="zip-run")

    assert artifacts.run_id == "zip-run"
    con = duckdb.connect(str(db_path))
    runs = con.execute("select count(*) from runs where run_id = ?", ["zip-run"]).fetchone()[0]
    con.close()
    assert runs == 1
