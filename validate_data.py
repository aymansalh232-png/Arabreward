"""Validate downloaded compressed candle files against the downloader manifest."""
from __future__ import annotations

import csv
import gzip
import json
import math
from datetime import datetime, timezone
from pathlib import Path

from config import RAW_DIR, REPORT_DIR, TIMEFRAMES


def validate_file(path: Path, timeframe: str) -> dict:
    report = {
        "file": path.name,
        "timeframe": timeframe,
        "rows": 0,
        "duplicates": 0,
        "out_of_order": 0,
        "invalid_ohlc": 0,
        "invalid_values": 0,
        "wrong_timeframe": 0,
        "first_timestamp_utc": None,
        "last_timestamp_utc": None,
        "status": "ok",
        "warnings": [],
    }

    seen = set()
    previous = None

    try:
        with gzip.open(path, "rt", newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)

            required = {
                "timestamp_utc", "open", "high", "low", "close",
                "tick_volume", "symbol", "symbol_id", "timeframe",
            }

            if not required.issubset(set(reader.fieldnames or [])):
                missing = required - set(reader.fieldnames or [])
                raise ValueError(f"Missing columns: {sorted(missing)}")

            for row in reader:
                report["rows"] += 1

                try:
                    ts_text = row["timestamp_utc"]

                    ts = int(datetime.strptime(
                        ts_text, "%Y-%m-%dT%H:%M:%SZ"
                    ).replace(tzinfo=timezone.utc).timestamp())

                    o, h, l, c = (
                        float(row["open"]),
                        float(row["high"]),
                        float(row["low"]),
                        float(row["close"]),
                    )

                    volume = int(row["tick_volume"])

                    if not all(math.isfinite(x) for x in (o, h, l, c)):
                        raise ValueError("Non-finite price")

                    if volume < 0:
                        raise ValueError("Negative tick volume")

                except Exception:
                    report["invalid_values"] += 1
                    continue

                if row.get("timeframe") != timeframe:
                    report["wrong_timeframe"] += 1

                if ts in seen:
                    report["duplicates"] += 1

                seen.add(ts)

                if previous is not None and ts <= previous:
                    report["out_of_order"] += 1

                previous = ts

                if not (l <= min(o, c) and max(o, c) <= h):
                    report["invalid_ohlc"] += 1

                if report["first_timestamp_utc"] is None:
                    report["first_timestamp_utc"] = ts_text

                report["last_timestamp_utc"] = ts_text

    except Exception as exc:
        report["status"] = "error"
        report["warnings"].append(str(exc))
        return report

    if report["rows"] == 0:
        report["status"] = "error"
        report["warnings"].append("No candles were found.")

    error_keys = (
        "duplicates",
        "out_of_order",
        "invalid_ohlc",
        "invalid_values",
        "wrong_timeframe",
    )

    if any(report[key] for key in error_keys):
        report["status"] = "error"

    return report


def load_completed_manifest() -> dict:
    candidates = sorted(RAW_DIR.glob("manifest_*.json"))

    if not candidates:
        legacy = RAW_DIR / "manifest.json"
        if legacy.exists():
            candidates = [legacy]

    completed = []

    for path in candidates:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))

            if isinstance(value, dict) and value.get("status") == "completed":
                completed.append((path, value))

        except Exception as exc:
            print(f"WARNING: Cannot read {path.name}: {exc}")

    if len(completed) != 1:
        names = [path.name for path, _ in completed]

        raise RuntimeError(
            "Expected exactly one completed manifest; "
            f"found {len(completed)}: {names}"
        )

    return completed[0][1]


def main() -> int:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    try:
        manifest = load_completed_manifest()

    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1

    symbol = str(
        manifest.get("symbol_name")
        or manifest.get("symbol_requested")
        or "EURUSD"
    )

    reports = []

    for timeframe in TIMEFRAMES:
        path = RAW_DIR / f"{symbol}_{timeframe}.csv.gz"

        if not path.exists():
            reports.append({
                "file": path.name,
                "timeframe": timeframe,
                "status": "error",
                "rows": 0,
                "warnings": ["Expected timeframe file is missing."],
            })
        else:
            reports.append(validate_file(path, timeframe))

    result = {
        "project": "AYMAN HISTORICAL DATA VALIDATION",
        "validated_utc": datetime.now(timezone.utc).isoformat(),
        "source": manifest.get("source", "cTrader Open API"),
        "symbol": symbol,
        "history_years": manifest.get("history_years"),
        "history_start_ms": manifest.get("history_start_ms"),
        "history_end_ms": manifest.get("history_end_ms"),
        "manifest_status": manifest.get("status"),
        "timeframes": reports,
        "overall_status": (
            "passed"
            if all(item.get("status") == "ok" for item in reports)
            else "failed"
        ),
    }

    output = REPORT_DIR / "validation_report.json"

    output.write_text(
        json.dumps(result, indent=2),
        encoding="utf-8",
    )

    print("\n========== AYMAN DATA VALIDATION ==========")
    print(f"Symbol: {symbol}")

    for item in reports:
        print(
            f"{item['timeframe']}: "
            f"status={item['status']} "
            f"rows={item.get('rows', 0):,} "
            f"duplicates={item.get('duplicates', 0)} "
            f"bad_ohlc={item.get('invalid_ohlc', 0)} "
            f"wrong_tf={item.get('wrong_timeframe', 0)}"
        )

        for warning in item.get("warnings", []):
            print("WARNING:", warning)

    print("OVERALL:", result["overall_status"].upper())
    print("Report:", output)

    return 0 if result["overall_status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
