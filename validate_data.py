"""Validate downloaded compressed CSV candle files and write a JSON report."""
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
                raise ValueError(f"Missing columns: {required - set(reader.fieldnames or [])}")

            for row in reader:
                report["rows"] += 1
                ts_text = row["timestamp_utc"]
                try:
                    ts = int(datetime.strptime(
                        ts_text, "%Y-%m-%dT%H:%M:%SZ"
                    ).replace(tzinfo=timezone.utc).timestamp())
                    o, h, l, c = (
                        float(row["open"]), float(row["high"]),
                        float(row["low"]), float(row["close"])
                    )
                    volume = int(row["tick_volume"])
                    if not all(math.isfinite(x) for x in (o, h, l, c)):
                        raise ValueError("Non-finite price")
                    if volume < 0:
                        raise ValueError("Negative tick volume")
                except Exception:
                    report["invalid_values"] += 1
                    continue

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
        report["warnings"].append("No candles were found in this file.")

    if any(report[k] for k in (
        "duplicates", "out_of_order", "invalid_ohlc", "invalid_values"
    )):
        report["status"] = "error"

    return report


def main() -> int:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = RAW_DIR / "manifest.json"
    if not manifest_path.exists():
        print("ERROR: data/raw/manifest.json not found.")
        return 1

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("status") != "completed":
        print(f"ERROR: download status is {manifest.get('status')!r}, not completed.")
        return 1

    reports = []
    for timeframe in TIMEFRAMES:
        path = RAW_DIR / f"EURUSD_{timeframe}.csv.gz"
        if not path.exists():
            reports.append({
                "file": path.name,
                "timeframe": timeframe,
                "status": "error",
                "warnings": ["Expected timeframe file is missing."],
            })
        else:
            reports.append(validate_file(path, timeframe))

    result = {
        "project": "AYMAN EURUSD DATA VALIDATION",
        "validated_utc": datetime.now(timezone.utc).isoformat(),
        "source": "cTrader Open API",
        "manifest_status": manifest.get("status"),
        "timeframes": reports,
        "overall_status": (
            "passed" if all(r.get("status") == "ok" for r in reports)
            else "failed"
        ),
    }

    output = REPORT_DIR / "validation_report.json"
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")

    print("\n========== AYMAN DATA VALIDATION ==========")
    for item in reports:
        print(
            f"{item['timeframe']}: status={item['status']} "
            f"rows={item.get('rows', 0):,} "
            f"duplicates={item.get('duplicates', 0)} "
            f"bad_ohlc={item.get('invalid_ohlc', 0)}"
        )
        for warning in item.get("warnings", []):
            print("  WARNING:", warning)
    print("OVERALL:", result["overall_status"].upper())
    print("Report:", output)

    return 0 if result["overall_status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
  
