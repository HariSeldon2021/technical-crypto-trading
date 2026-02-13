"""Common project paths."""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "configs"
USER_DATA_DIR = PROJECT_ROOT / "user_data"
BACKTEST_RESULTS_DIR = USER_DATA_DIR / "backtest_results"
REPORTS_DIR = PROJECT_ROOT / "reports"
DB_PATH = REPORTS_DIR / "backtest_metrics.duckdb"
