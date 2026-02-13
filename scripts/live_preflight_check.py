"""Basic preflight checks before switching to live mode."""

from __future__ import annotations

import json
import os
from pathlib import Path

REQUIRED_ENV = ["BINANCE_API_KEY", "BINANCE_API_SECRET"]
REQUIRED_CONFIGS = [
    Path("configs/config.base.json"),
    Path("configs/config.live.json"),
]


def main() -> int:
    missing_env = [name for name in REQUIRED_ENV if not os.getenv(name, "").strip()]
    missing_files = [str(path) for path in REQUIRED_CONFIGS if not path.exists()]

    if missing_env:
        print("Missing env vars:", ", ".join(missing_env))
    if missing_files:
        print("Missing config files:", ", ".join(missing_files))

    if missing_env or missing_files:
        return 1

    with Path("configs/config.live.json").open("r", encoding="utf-8") as handle:
        live_cfg = json.load(handle)
    if live_cfg.get("dry_run", True):
        print("config.live.json still has dry_run=true")
        return 1

    print("Live preflight check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
