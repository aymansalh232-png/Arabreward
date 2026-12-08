"""Central configuration for the EUR/USD historical-data pipeline."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "data" / "raw"
REPORT_DIR = ROOT / "data" / "reports"

TIMEFRAMES = {
    # Conservative chunks keep each request comfortably below cTrader's
    # documented maximum time span and keep response sizes manageable.
    "M1":  {"enum": "M1",  "seconds": 60,    "chunk_days": 3},
    "M5":  {"enum": "M5",  "seconds": 300,   "chunk_days": 14},
    "M15": {"enum": "M15", "seconds": 900,   "chunk_days": 45},
    "H1":  {"enum": "H1",  "seconds": 3600,  "chunk_days": 180},
    "H4":  {"enum": "H4",  "seconds": 14400, "chunk_days": 350},
}

CSV_FIELDS = [
    "timestamp_utc",
    "open",
    "high",
    "low",
    "close",
    "tick_volume",
    "symbol",
    "symbol_id",
    "timeframe",
]


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name, "").strip()
    return int(value) if value else default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name, "").strip()
    return float(value) if value else default


@dataclass(frozen=True)
class Settings:
    client_id: str
    client_secret: str
    access_token: str
    account_id: int | None
    environment: str
    symbol_name: str
    history_years: int
    chunk_delay_seconds: float
    max_retries: int
    request_timeout_seconds: int
    reset_data: bool

    @classmethod
    def from_env(cls) -> "Settings":
        client_id = os.getenv("CTRADER_CLIENT_ID", "").strip()
        client_secret = os.getenv("CTRADER_CLIENT_SECRET", "").strip()
        access_token = os.getenv("CTRADER_ACCESS_TOKEN", "").strip()

        missing = [
            name for name, value in (
                ("CTRADER_CLIENT_ID", client_id),
                ("CTRADER_CLIENT_SECRET", client_secret),
                ("CTRADER_ACCESS_TOKEN", access_token),
            ) if not value
        ]
        if missing:
            raise RuntimeError(
                "Missing required GitHub Secrets: " + ", ".join(missing)
            )

        raw_account_id = os.getenv("CTRADER_ACCOUNT_ID", "").strip()
        account_id = int(raw_account_id) if raw_account_id else None

        environment = (os.getenv("CTRADER_ENV", "").strip() or "demo").lower()
        if environment not in {"demo", "live"}:
            raise ValueError("CTRADER_ENV must be 'demo' or 'live'.")

        years = _env_int("HISTORY_YEARS", 2)
        if not 1 <= years <= 5:
            raise ValueError("HISTORY_YEARS must be between 1 and 5.")

        delay = _env_float("CHUNK_DELAY_SECONDS", 0.35)
        if delay < 0.2:
            raise ValueError(
                "CHUNK_DELAY_SECONDS must be at least 0.2 to stay conservative."
            )

        return cls(
            client_id=client_id,
            client_secret=client_secret,
            access_token=access_token,
            account_id=account_id,
            environment=environment,
            symbol_name=(os.getenv("CTRADER_SYMBOL_NAME", "").strip() or "EURUSD"),
            history_years=years,
            chunk_delay_seconds=delay,
            max_retries=_env_int("MAX_RETRIES", 4),
            request_timeout_seconds=_env_int("REQUEST_TIMEOUT_SECONDS", 60),
            reset_data=os.getenv("RESET_DATA", "1").strip().lower()
                        not in {"0", "false", "no"},
        )
