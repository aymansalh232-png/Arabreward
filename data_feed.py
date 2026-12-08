"""
AYMAN EUR/USD historical data downloader.

Downloads M1, M5, M15, H1 and H4 candles from cTrader Open API.
Requests are serialized, chunked, retried, and written incrementally to gzip CSV.
The manifest is updated after every completed batch so GitHub Actions can resume.
"""
from __future__ import annotations

import csv
import gzip
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from twisted.internet import reactor

from ctrader_open_api import Client, Protobuf, TcpProtocol, EndPoints
from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoHeartbeatEvent
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq,
    ProtoOAApplicationAuthRes,
    ProtoOAGetAccountListByAccessTokenReq,
    ProtoOAGetAccountListByAccessTokenRes,
    ProtoOAAccountAuthReq,
    ProtoOAAccountAuthRes,
    ProtoOASymbolsListReq,
    ProtoOASymbolsListRes,
    ProtoOAGetTrendbarsReq,
    ProtoOAGetTrendbarsRes,
    ProtoOAErrorRes,
)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOATrendbarPeriod

from config import CSV_FIELDS, RAW_DIR, TIMEFRAMES, Settings
from data_utils import normalize_symbol, trendbar_to_row, chunk_ranges


class CTraderHistoricalDownloader:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = None
        self.account_id = settings.account_id
        self.symbol_id: int | None = None
        self.symbol_name = settings.symbol_name

        self.stage = "connecting"
        self.tasks: list[tuple[str, int, int]] = []
        self.task_index = 0
        self.current_task: tuple[str, int, int] | None = None
        self.retry_count = 0
        self.timeout_call = None
        self.finished = False
        self.failed = False

        self.rows_written = {tf: 0 for tf in TIMEFRAMES}
        self.seen_timestamps = {tf: set() for tf in TIMEFRAMES}
        self.previous_manifest: dict[str, Any] = {}
        self.manifest: dict[str, Any] = {
            "project": "AYMAN EURUSD HISTORICAL DATA",
            "source": "cTrader Open API",
            "symbol_requested": self.symbol_name,
            "environment": self.settings.environment,
            "history_years": self.settings.history_years,
            "timeframes": list(TIMEFRAMES.keys()),
            "completed_chunks": [],
            "started_utc": datetime.now(timezone.utc).isoformat(),
            "status": "running",
        }

    def log(self, message: str) -> None:
        print(f"[AYMAN-DATA] {message}", flush=True)

    def start(self) -> None:
        host = (
            EndPoints.PROTOBUF_LIVE_HOST
            if self.settings.environment == "live"
            else EndPoints.PROTOBUF_DEMO_HOST
        )
        self.log(f"Connecting to cTrader ({self.settings.environment.upper()})...")
        self.client = Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol)
        self.client.setConnectedCallback(self.on_connected)
        self.client.setDisconnectedCallback(self.on_disconnected)
        self.client.setMessageReceivedCallback(self.on_message)
        self.client.startService()

    def on_connected(self, client) -> None:
        self.log("TCP connection established.")
        request = ProtoOAApplicationAuthReq()
        request.clientId = self.settings.client_id
        request.clientSecret = self.settings.client_secret
        self.send(request, "application_auth")

    def on_disconnected(self, client, reason) -> None:
        self.log(f"Disconnected: {reason}")
        if not self.finished and not self.failed:
            self.fail("Connection dropped before the download completed.")

    def send(self, request, stage: str) -> None:
        self.stage = stage
        self.arm_timeout()
        try:
            deferred = self.client.send(request)
            deferred.addErrback(self.on_send_error)
        except Exception as exc:
            self.handle_request_error(f"Send exception: {exc}")

    def on_send_error(self, failure):
        self.handle_request_error(f"SDK send error: {failure}")
        return None

    def arm_timeout(self) -> None:
        self.cancel_timeout()
        self.timeout_call = reactor.callLater(
            self.settings.request_timeout_seconds, self.on_timeout
        )

    def cancel_timeout(self) -> None:
        if self.timeout_call is not None and self.timeout_call.active():
            self.timeout_call.cancel()
        self.timeout_call = None

    def on_timeout(self) -> None:
        self.timeout_call = None
        self.handle_request_error(f"Timeout waiting for response at stage={self.stage}")

    def on_message(self, client, message) -> None:
        try:
            payload = Protobuf.extract(message)
        except Exception:
            payload = message

        if isinstance(payload, ProtoHeartbeatEvent):
            return

        if isinstance(payload, ProtoOAErrorRes):
            error_text = (
                f"cTrader API error: {getattr(payload, 'errorCode', 'unknown')} "
                f"{getattr(payload, 'description', '')}"
            )
            self.handle_request_error(error_text)
            return

        if isinstance(payload, ProtoOAApplicationAuthRes):
            self.cancel_timeout()
            self.log("Application AUTHORIZED.")
            request = ProtoOAGetAccountListByAccessTokenReq()
            request.accessToken = self.settings.access_token
            self.send(request, "account_list")
            return

        if isinstance(payload, ProtoOAGetAccountListByAccessTokenRes):
            self.cancel_timeout()
            accounts = list(getattr(payload, "ctidTraderAccount", []))
            if not accounts:
                self.fail("No cTrader accounts were returned for this access token.")
                return

            account_ids = [int(a.ctidTraderAccountId) for a in accounts]
            if self.account_id is not None:
                if int(self.account_id) not in account_ids:
                    self.fail(
                        "CTRADER_ACCOUNT_ID is not present in the token account list. "
                        f"Available IDs: {account_ids}"
                    )
                    return
            elif len(account_ids) == 1:
                self.account_id = account_ids[0]
            else:
                self.fail(
                    "Multiple accounts are linked to this token. Set the "
                    "CTRADER_ACCOUNT_ID GitHub Secret. "
                    f"Available IDs: {account_ids}"
                )
                return

            self.log(f"Selected account ID: {self.account_id}")
            request = ProtoOAAccountAuthReq()
            request.ctidTraderAccountId = int(self.account_id)
            request.accessToken = self.settings.access_token
            self.send(request, "account_auth")
            return

        if isinstance(payload, ProtoOAAccountAuthRes):
            self.cancel_timeout()
            self.log("ACCOUNT AUTHORIZED.")
            request = ProtoOASymbolsListReq()
            request.ctidTraderAccountId = int(self.account_id)
            request.includeArchivedSymbols = False
            self.send(request, "symbols")
            return

        if isinstance(payload, ProtoOASymbolsListRes):
            self.cancel_timeout()
            self.handle_symbols(payload)
            return

        if isinstance(payload, ProtoOAGetTrendbarsRes):
            self.cancel_timeout()
            self.handle_trendbars(payload)
            return

    def read_previous_manifest(self) -> dict[str, Any]:
        path = RAW_DIR / "manifest.json"
        if not path.exists():
            return {}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except Exception as exc:
            self.log(f"Previous manifest is unreadable: {exc}")
            return {}

    def handle_symbols(self, response) -> None:
        symbols = list(getattr(response, "symbol", []))
        target = normalize_symbol(self.symbol_name)
        matches = [
            symbol for symbol in symbols
            if normalize_symbol(getattr(symbol, "symbolName", "")) == target
        ]

        if not matches:
            similar = [
                getattr(symbol, "symbolName", "")
                for symbol in symbols
                if target in normalize_symbol(getattr(symbol, "symbolName", ""))
                or normalize_symbol(getattr(symbol, "symbolName", "")) in target
            ][:20]
            self.fail(
                f"Symbol '{self.symbol_name}' was not found. Similar symbols: "
                f"{similar}. Set CTRADER_SYMBOL_NAME to the exact broker symbol."
            )
            return

        if len(matches) != 1:
            names = [getattr(symbol, "symbolName", "") for symbol in matches]
            self.fail(f"Ambiguous symbol match: {names}")
            return

        symbol = matches[0]
        self.symbol_id = int(symbol.symbolId)
        self.symbol_name = str(symbol.symbolName)

        self.previous_manifest = self.read_previous_manifest()
        old_id = self.previous_manifest.get("symbol_id")
        old_name = self.previous_manifest.get("symbol_name")

        if not self.settings.reset_data:
            if old_id is not None and int(old_id) != self.symbol_id:
                self.fail(
                    "Cached symbol ID differs from the current account. "
                    "Run with reset_data=true to avoid mixing datasets."
                )
                return
            if old_name and str(old_name) != self.symbol_name:
                self.fail(
                    "Cached symbol name differs from the current account. "
                    "Run with reset_data=true to avoid mixing datasets."
                )
                return

        self.manifest["symbol_id"] = self.symbol_id
        self.manifest["symbol_name"] = self.symbol_name
        self.manifest["account_id"] = int(self.account_id)
        self.log(f"Symbol resolved: {self.symbol_name} (ID {self.symbol_id}).")

        self.prepare_tasks()
        if self.failed:
            return

        self.log(
            f"Prepared {len(self.tasks)} remaining batches across "
            f"{len(TIMEFRAMES)} timeframes."
        )
        self.request_next_task()

    def prepare_tasks(self) -> None:
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        manifest_path = RAW_DIR / "manifest.json"

        if self.settings.reset_data:
            self.log("RESET_DATA=true: deleting previous candle files and manifest.")
            for path in RAW_DIR.glob("EURUSD_*.csv.gz"):
                path.unlink()
            if manifest_path.exists():
                manifest_path.unlink()
            self.previous_manifest = {}
        else:
            self.previous_manifest = self.previous_manifest or self.read_previous_manifest()

            # CSV files without a manifest cannot be safely resumed.
            csv_files = list(RAW_DIR.glob("EURUSD_*.csv.gz"))
            if csv_files and not self.previous_manifest:
                self.log("Cached CSV files have no valid manifest; removing them safely.")
                for path in csv_files:
                    path.unlink()

        previous = self.previous_manifest
        reusable_window = (
            not self.settings.reset_data
            and previous.get("history_start_ms") is not None
            and previous.get("history_end_ms") is not None
            and int(previous.get("history_years", -1)) == self.settings.history_years
            and previous.get("environment", self.settings.environment)
                == self.settings.environment
            and previous.get("symbol_name", self.symbol_name) == self.symbol_name
            and int(previous.get("symbol_id", self.symbol_id)) == self.symbol_id
        )

        if reusable_window:
            start_ms = int(previous["history_start_ms"])
            end_ms = int(previous["history_end_ms"])
            self.log("Resuming the exact historical UTC window from the saved manifest.")
        else:
            if previous and not self.settings.reset_data:
                self.log(
                    "Cached manifest settings differ; clearing cached candles "
                    "and starting a new consistent date window."
                )
                for path in RAW_DIR.glob("EURUSD_*.csv.gz"):
                    path.unlink()
            end = datetime.now(timezone.utc)
            start = end - timedelta(days=365.25 * self.settings.history_years)
            start_ms = int(start.timestamp() * 1000)
            end_ms = int(end.timestamp() * 1000)

        all_tasks: list[tuple[str, int, int]] = []
        for timeframe, cfg in TIMEFRAMES.items():
            for from_ms, to_ms in chunk_ranges(start_ms, end_ms, int(cfg["chunk_days"])):
                all_tasks.append((timeframe, from_ms, to_ms))

        if reusable_window:
            self.manifest["completed_chunks"] = list(previous.get("completed_chunks", []))
            self.manifest["started_utc"] = previous.get(
                "started_utc", self.manifest["started_utc"]
            )
            self._load_existing_rows()

        completed = {
            (str(item.get("timeframe")), int(item.get("from_ms", -1)),
             int(item.get("to_ms", -1)))
            for item in self.manifest.get("completed_chunks", [])
        }
        self.tasks = [
            task for task in all_tasks
            if (task[0], task[1], task[2]) not in completed
        ]

        self.manifest.update({
            "project": "AYMAN EURUSD HISTORICAL DATA",
            "source": "cTrader Open API",
            "symbol_requested": self.settings.symbol_name,
            "symbol_name": self.symbol_name,
            "symbol_id": self.symbol_id,
            "account_id": int(self.account_id),
            "environment": self.settings.environment,
            "history_years": self.settings.history_years,
            "history_start_ms": start_ms,
            "history_end_ms": end_ms,
            "timeframes": list(TIMEFRAMES.keys()),
            "status": "running",
            "last_updated_utc": datetime.now(timezone.utc).isoformat(),
        })
        self.manifest.pop("error", None)
        self.write_manifest()
        self.log(
            f"Resume check: {len(completed)} completed batches; "
            f"{len(self.tasks)} batches remain."
        )

    def _load_existing_rows(self) -> None:
        for timeframe in TIMEFRAMES:
            path = RAW_DIR / f"EURUSD_{timeframe}.csv.gz"
            if not path.exists():
                continue
            try:
                with gzip.open(path, "rt", newline="", encoding="utf-8") as handle:
                    reader = csv.DictReader(handle)
                    expected = set(CSV_FIELDS)
                    if not expected.issubset(set(reader.fieldnames or [])):
                        raise ValueError("CSV header does not match expected columns.")
                    for row in reader:
                        stamp = datetime.strptime(
                            row["timestamp_utc"], "%Y-%m-%dT%H:%M:%SZ"
                        ).replace(tzinfo=timezone.utc)
                        timestamp = int(stamp.timestamp())
                        self.seen_timestamps[timeframe].add(timestamp)
                        self.rows_written[timeframe] += 1
            except Exception as exc:
                self.fail(f"Could not load cached {timeframe} CSV for resume: {exc}")
                return

    def request_next_task(self) -> None:
        if self.finished or self.failed:
            return
        if self.task_index >= len(self.tasks):
            self.finish_success()
            return

        self.current_task = self.tasks[self.task_index]
        timeframe, start_ms, end_ms = self.current_task
        request = ProtoOAGetTrendbarsReq()
        request.ctidTraderAccountId = int(self.account_id)
        request.symbolId = int(self.symbol_id)
        request.period = ProtoOATrendbarPeriod.Value(TIMEFRAMES[timeframe]["enum"])
        request.fromTimestamp = int(start_ms)
        request.toTimestamp = int(end_ms)

        self.retry_count = 0
        self.log(
            f"Batch {self.task_index + 1}/{len(self.tasks)} | {timeframe} | "
            f"{datetime.fromtimestamp(start_ms / 1000, timezone.utc).date()} -> "
            f"{datetime.fromtimestamp(end_ms / 1000, timezone.utc).date()}"
        )
        self.send(request, "trendbars")

    def handle_trendbars(self, response) -> None:
        if self.current_task is None:
            self.fail("Received trendbars without an active batch.")
            return

        timeframe, range_start, range_end = self.current_task

        # If the API signals truncation, split the interval and fetch both halves.
        if bool(getattr(response, "hasMore", False)):
            if range_end - range_start <= 60_000:
                self.fail(
                    "cTrader returned hasMore for a range of one minute or less; "
                    "the result cannot be safely split further."
                )
                return
            midpoint = ((range_start + range_end) // 2 // 60_000) * 60_000
            if midpoint <= range_start or midpoint >= range_end:
                self.fail("Could not split a truncated historical interval safely.")
                return

            left = (timeframe, range_start, midpoint)
            right = (timeframe, midpoint + 1, range_end)
            self.tasks[self.task_index:self.task_index + 1] = [left, right]
            self.current_task = None
            self.log(f"hasMore=true: split {timeframe} batch into two smaller requests.")
            reactor.callLater(self.settings.chunk_delay_seconds, self.request_next_task)
            return

        cfg = TIMEFRAMES[timeframe]
        now_utc = datetime.now(timezone.utc)
        converted = []
        try:
            for bar in getattr(response, "trendbar", []):
                row = trendbar_to_row(
                    bar,
                    timeframe=timeframe,
                    symbol=self.symbol_name,
                    symbol_id=self.symbol_id,
                    timeframe_seconds=int(cfg["seconds"]),
                    now_utc=now_utc,
                )
                if row is not None:
                    converted.append(row)
        except Exception as exc:
            self.handle_request_error(f"Invalid trendbar data: {exc}")
            return

        converted.sort(key=lambda item: item["_timestamp"])
        new_rows = []
        seen = self.seen_timestamps[timeframe]
        for row in converted:
            timestamp = int(row["_timestamp"])
            if timestamp in seen:
                continue
            seen.add(timestamp)
            row.pop("_timestamp", None)
            new_rows.append(row)

        try:
            self.append_rows(timeframe, new_rows)
        except Exception as exc:
            self.handle_request_error(f"Could not write {timeframe} CSV: {exc}")
            return

        self.rows_written[timeframe] += len(new_rows)
        self.manifest.setdefault("completed_chunks", []).append({
            "timeframe": timeframe,
            "from_ms": int(range_start),
            "to_ms": int(range_end),
            "received": len(getattr(response, "trendbar", [])),
            "written": len(new_rows),
            "completed_utc": datetime.now(timezone.utc).isoformat(),
        })
        self.write_manifest()

        self.log(
            f"Batch saved: received={len(getattr(response, 'trendbar', []))}, "
            f"new={len(new_rows)}, {timeframe} total={self.rows_written[timeframe]}."
        )
        self.task_index += 1
        reactor.callLater(self.settings.chunk_delay_seconds, self.request_next_task)

    def append_rows(self, timeframe: str, rows: list[dict]) -> None:
        if not rows:
            return
        path = RAW_DIR / f"EURUSD_{timeframe}.csv.gz"
        needs_header = not path.exists() or path.stat().st_size == 0
        with gzip.open(path, "at", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            if needs_header:
                writer.writeheader()
            writer.writerows(rows)

    def handle_request_error(self, message: str) -> None:
        self.cancel_timeout()
        self.log(message)

        if self.stage == "trendbars" and self.current_task is not None:
            if self.retry_count < self.settings.max_retries:
                self.retry_count += 1
                delay = min(2 ** self.retry_count, 30)
                self.log(
                    f"Retrying current batch ({self.retry_count}/"
                    f"{self.settings.max_retries}) in {delay}s."
                )
                reactor.callLater(delay, self.resend_current_task)
                return

            self.fail(
                "A historical batch failed after maximum retries. "
                "Partial data and manifest will be uploaded for diagnosis."
            )
            return

        self.fail(message)

    def resend_current_task(self) -> None:
        if self.finished or self.failed or self.current_task is None:
            return
        timeframe, start_ms, end_ms = self.current_task
        request = ProtoOAGetTrendbarsReq()
        request.ctidTraderAccountId = int(self.account_id)
        request.symbolId = int(self.symbol_id)
        request.period = ProtoOATrendbarPeriod.Value(TIMEFRAMES[timeframe]["enum"])
        request.fromTimestamp = int(start_ms)
        request.toTimestamp = int(end_ms)
        self.log(f"Resending {timeframe} batch ({self.retry_count}/{self.settings.max_retries}).")
        self.send(request, "trendbars")

    def write_manifest(self) -> None:
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        self.manifest["last_updated_utc"] = datetime.now(timezone.utc).isoformat()
        temporary = RAW_DIR / "manifest.json.tmp"
        destination = RAW_DIR / "manifest.json"
        temporary.write_text(
            json.dumps(self.manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        temporary.replace(destination)

    def finish_success(self) -> None:
        if self.finished or self.failed:
            return
        self.cancel_timeout()
        self.finished = True
        self.manifest["status"] = "completed"
        self.manifest["completed_utc"] = datetime.now(timezone.utc).isoformat()
        self.manifest["rows_written"] = dict(self.rows_written)
        self.manifest["completed_batches"] = len(self.manifest.get("completed_chunks", []))
        self.write_manifest()

        self.log("==============================================")
        self.log("DOWNLOAD COMPLETED")
        for timeframe, count in self.rows_written.items():
            self.log(f"{timeframe}: {count:,} candles")
        self.log(f"Manifest: {RAW_DIR / 'manifest.json'}")
        self.stop_reactor(0)

    def fail(self, message: str) -> None:
        if self.failed or self.finished:
            return
        self.cancel_timeout()
        self.failed = True
        self.manifest["status"] = "failed"
        self.manifest["error"] = str(message)
        self.manifest["failed_utc"] = datetime.now(timezone.utc).isoformat()
        self.manifest["rows_written"] = dict(self.rows_written)
        try:
            self.write_manifest()
        except Exception as exc:
            self.log(f"Could not write failure manifest: {exc}")
        self.log(f"FATAL: {message}")
        self.stop_reactor(1)

    def stop_reactor(self, exit_code: int) -> None:
        def stop():
            if self.client is not None:
                try:
                    self.client.stopService()
                except Exception:
                    pass
            if reactor.running:
                reactor.stop()

        self.exit_code = exit_code
        if reactor.running:
            reactor.callLater(0, stop)


def main() -> int:
    try:
        settings = Settings.from_env()
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        downloader = CTraderHistoricalDownloader(settings)
        downloader.exit_code = 1
        downloader.start()
        reactor.run()
        return int(getattr(downloader, "exit_code", 1))
    except KeyboardInterrupt:
        print("[AYMAN-DATA] Interrupted by user.", flush=True)
        return 130
    except Exception as exc:
        print(f"[AYMAN-DATA] STARTUP ERROR: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
