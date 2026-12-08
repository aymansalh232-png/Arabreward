"""Pure helpers used by the downloader and unit tests."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable


PRICE_SCALE = 100000.0


def normalize_symbol(name: str) -> str:
    return "".join(ch for ch in name.upper() if ch.isalnum())


def relative_price(value: int | float, digits: int = 5) -> float:
    return round(float(value) / PRICE_SCALE, digits)


def trendbar_to_row(
    trendbar,
    timeframe: str,
    symbol: str,
    symbol_id: int,
    timeframe_seconds: int,
    now_utc: datetime | None = None,
) -> dict | None:
    """
    Convert cTrader's relative-price trendbar to OHLC.
    cTrader stores the bar timestamp as UTC minutes and prices as 1/100000.
    Incomplete current bars are discarded to avoid look-ahead contamination.
    """
    stamp_minutes = int(trendbar.utcTimestampInMinutes)
    if stamp_minutes <= 0:
        return None

    start_seconds = stamp_minutes * 60
    now_utc = now_utc or datetime.now(timezone.utc)
    if start_seconds + timeframe_seconds > int(now_utc.timestamp()):
        return None

    low_raw = int(trendbar.low)
    open_raw = low_raw + int(trendbar.deltaOpen)
    close_raw = low_raw + int(trendbar.deltaClose)
    high_raw = low_raw + int(trendbar.deltaHigh)

    low = relative_price(low_raw)
    open_ = relative_price(open_raw)
    high = relative_price(high_raw)
    close = relative_price(close_raw)

    if not (low <= min(open_, close) <= max(open_, close) <= high):
        raise ValueError(
            f"Invalid OHLC relationship at {start_seconds}: "
            f"O={open_}, H={high}, L={low}, C={close}"
        )

    timestamp = datetime.fromtimestamp(start_seconds, tz=timezone.utc)
    return {
        "timestamp_utc": timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "open": f"{open_:.5f}",
        "high": f"{high:.5f}",
        "low": f"{low:.5f}",
        "close": f"{close:.5f}",
        "tick_volume": int(getattr(trendbar, "volume", 0)),
        "symbol": symbol,
        "symbol_id": int(symbol_id),
        "timeframe": timeframe,
        "_timestamp": start_seconds,
    }


def chunk_ranges(start_ms: int, end_ms: int, chunk_days: int) -> list[tuple[int, int]]:
    """Create non-overlapping UTC millisecond ranges."""
    if end_ms <= start_ms:
        raise ValueError("end_ms must be greater than start_ms")
    step = int(chunk_days * 86400 * 1000)
    ranges = []
    cursor = int(start_ms)
    while cursor < end_ms:
        chunk_end = min(cursor + step, end_ms)
        ranges.append((cursor, chunk_end))
        cursor = chunk_end + 1
    return ranges


def validate_ohlc(open_: float, high: float, low: float, close: float) -> bool:
    return low <= min(open_, close) and max(open_, close) <= high
  
