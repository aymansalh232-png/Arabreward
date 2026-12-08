"""
AYMAN EUR/USD historical data downloader.

Downloads M1, M5, M15, H1 and H4 candles from cTrader Open API.
Requests are serialized, chunked conservatively, retried, and written
incrementally as compressed CSV files.
"""
from __future__ import annotations

import csv
import gzip
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
        self.symbol_id = None
        self.symbol_name = settings.symbol_name
        self.symbol_digits = 5

        self.stage = "connecting"
        self.tasks: list[tuple[str, int, int]] = []
        self.task_index = 0
        self.current_task = None
        self.retry_count = 0
        self.timeout_call = None
        self.heartbeat_call = None
        self.finished = False
        self.failed = False

        self.rows_written = {tf: 0 for tf in TIMEFRAMES}
        self.seen_timestamps = {tf: set() for tf in TIMEFRAMES}
        self.manifest = {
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

    def log(self, message: str):
        print(f"[AYMAN-DATA] {message}", flush=True)

    def start(self):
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

    def on_connected(self, client):
        self.log("TCP connection established.")
        request = ProtoOAApplicationAuthReq()
        request.clientId = self.settings.client_id
        request.clientSecret = self.settings.client_secret
        self.send(request, "application_auth")

    def on_disconnected(self, client, reason):
        self.log(f"Disconnected: {reason}")
        if not self.finished:
            self.fail("Connection dropped before the download completed.")

    def send(self, request, stage: str):
        self.stage = stage
        self.arm_timeout()
        try:
            deferred = self.client.send(request)
            deferred.addErrback(self.on_send_error)
        except Exception as exc:
            self.handle_request_error(f"send exception: {exc}")

    def on_send_error(self, failure):
        self.handle_request_error(f"SDK send error: {failure}")
        return None

    def arm_timeout(self):
        if self.timeout_call and self.timeout_call.active():
            self.timeout_call.cancel()
        self.timeout_call = reactor.callLater(
            self.settings.request_timeout_seconds,
            self.on_timeout,
        )

    def cancel_timeout(self):
        if self.timeout_call and self.timeout_call.active():
            self.timeout_call.cancel()
        self.timeout_call = None

    def on_timeout(self):
        self.timeout_call = None
        self.handle_request_error(
            f"Timeout while waiting for response at stage={self.stage}"
        )

    def on_message(self, client, message):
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

            available_ids = [int(a.ctidTraderAccountId) for a in accounts]
            if self.account_id is not None:
                if self.account_id not in available_ids:
                    self.fail(
                        "CTRADER_ACCOUNT_ID is not present in the account list. "
                        f"Available IDs: {available_ids}"
                    )
                    return
            elif len(available_ids) == 1:
                self.account_id = available_ids[0]
            else:
                self.fail(
                    "More than one cTrader account is linked. Add the intended "
                    "account number as CTRADER_ACCOUNT_ID GitHub Secret. "
                    f"Available IDs: {available_ids}"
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

    def handle_symbols(self, response):
        symbols = list(getattr(response, "symbol", []))
        target = normalize_symbol(self.symbol_name)
        matches = [
            s for s in symbols
            if normalize_symbol(getattr(s, "symbolName", "")) == target
        ]
        if not matches:
            close_matches = [
                getattr(s, "symbolName", "")
                for s in symbols
                if target in normalize_symbol(getattr(s, "symbolName", ""))
                or normalize_symbol(getattr(s, "symbolName", "")) in target
            ][:20]
            self.fail(
                f"Symbol '{self.symbol_name}' was not found. Similar names: "
                f"{close_matches}. Set CTRADER_SYMBOL_NAME to the exact broker symbol."
            )
            return
        if len(matches) > 1:
            names = [getattr(s, "symbolName", "") for s in matches]
            self.fail(
                f"Multiple exact normalized matches found: {names}. "
                "Set CTRADER_SYMBOL_NAME to an unambiguous exact broker symbol."
            )
            return

        symbol = matches[0]
        self.symbol_id = int(symbol.symbolId)
        self.symbol_name = str(symbol.symbolName)

        saved_symbol_id = self.manifest.get("symbol_id")
        saved_symbol_name = self.manifest.get("symbol_name")
        if saved_symbol_id is not None and int(saved_symbol_id) != self.symbol_id:
            self.fail(
                "The cached symbol ID differs from the current cTrader account. "
                "Run with reset_data=true to avoid mixing datasets."
            )
            return
        if saved_symbol_name and str(saved_symbol_name) != self.symbol_name:
            self.fail(
                "The cached symbol name differs from the current cTrader account. "
                "Run with reset_data=true to avoid mixing datasets."
            )
            return

        self.manifest["symbol_id"] = self.symbol_id
        self.manifest["symbol_name"] = self.symbol_name
        self.manifest["account_id"] = self.account_id
        self.write_manifest()
        self.log(f"EUR/USD symbol resolved: {self.symbol_name} (ID {self.symbol_id}).")

        self.prepare_tasks()
        self.log(
            f"Prepared {len(self.tasks)} historical batches across "
            f"{len(TIMEFRAMES)} timeframes."
        )
        self.request_next_task()

    def prepare_tasks(self):
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        manifest_path = RAW_DIR / "manifest.json"
        previous_manifest = {}

        if self.settings.reset_data:
            for path in RAW_DIR.glob("EURUSD_*.csv.gz"):
                path.unlink()
            if manifest_path.exists():
                manifest_path.unlink()
        elif manifest_path.exists():
            try:
                previous_manifest = json.loads(
                    manifest_path.read_text(encoding="utf-8")
                )
            except Exception as exc:
                self.log(f"Previous manifest could not be read; starting clean: {exc}")
                previous_manifest = {}

        # Reuse the exact original UTC window on resume. This makes batch
        # boundaries stable between GitHub Actions runs.
        if (
            not self.settings.reset_data
            and previous_manifest.get("history_start_ms")
            and previous_manifest.get("history_end_ms")
            and int(previous_manifest.get("history_years", -1)) == self.settings.history_years
            and previous_manifest.get("environment", self.settings.environment)
                == self.settings.environment
        ):
            start_ms = int(previous_manifest["history_start_ms"])
            end_ms = int(previous_manifest["history_end_ms"])
            self.log("Resuming the exact historical date window from the saved manifest.")
        else:
            if previous_manifest and not self.settings.reset_data:
                self.log(
                    "Cached manifest settings differ from this run; "
                    "discarding cached candles and starting a clean window."
                )
                for path in RAW_DIR.glob("EURUSD_*.csv.gz"):
                    path.unlink()
                previous_manifest = {}
            end = datetime.now(timezone.utc)
            start = end - timedelta(days=365.25 * self.settings.history_years)
            start_ms = int(start.timestamp() * 1000)
            end_ms = int(end.timestamp() * 1000)

        all_tasks = []
        for timeframe, cfg in TIMEFRAMES.items():
            ranges = chunk_ranges(start_ms, end_ms, cfg["chunk_days"])
            for range_start, range_end in ranges:
                all_tasks.append((timeframe, range_start, range_end))

        if not self.settings.reset_data:
            self.manifest["completed_chunks"] = list(
                previous_manifest.get("completed_chunks", [])
            )
            self.manifest["started_utc"] = previous_manifest.get(
                "started_utc", self.manifest["started_utc"]
            )

            for timeframe in TIMEFRAMES:
                existing_file = RAW_DIR / f"EURUSD_{timeframe}.csv.gz"
                if not existing_file.exists():
                    continue
                try:
                    with gzip.open(existing_file, "rt", newline="", encoding="utf-8") as handle:
                        reader = csv.DictReader(handle)
                        for row in reader:
                            stamp = datetime.strptime(
                                row["timestamp_utc"], "%Y-%m-%dT%H:%M:%SZ"
                            ).replace(tzinfo=timezone.utc)
                            self.seen_timestamps[timeframe].add(int(stamp.timestamp()))
                            self.rows_written[timeframe] += 1
                except Exception as exc:
                    self.fail(
                        f"Could not read cached {timeframe} data for resume: {exc}"
                    )
                    return

        completed_keys = {
            (
                str(item.get("timeframe")),
                int(item.get("from_ms", -1)),
                int(item.get("to_ms", -1)),
            )
            for item in self.manifest.get("completed_chunks", [])
        }
        self.tasks = [
            task for task in all_tasks
            if (task[0], task[1], task[2]) not in completed_keys
        ]

        self.manifest["history_start_ms"] = start_ms
        self.manifest["history_end_ms"] = end_ms
        self.manifest["history_years"] = self.settings.history_years
        self.manifest["status"] = "running"
        self.manifest.pop("error", None)
        self.log(
            f"Resume check: {len(completed_keys)} completed batches found; "
            f"{len(self.tasks)} batches remain."
        )
        self.write_manifest()

    def request_next_task(self):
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
            f"{datetime.fromtimestamp(start_ms/1000, timezone.utc).date()} -> "
            f"{datetime.fromtimestamp(end_ms/1000, timezone.utc).date()}"
        )
        self.send(request, "trendbars")

    def handle_trendbars(self, response):
        if self.current_task is None:
            self.fail("Received trendbars without an active batch.")
            return

        timeframe, range_start, range_end = self.current_task
        cfg = TIMEFRAMES[timeframe]

        # cTrader may flag a response as truncated. Split that date range
        # recursively rather than silently accepting incomplete candles.
        if bool(getattr(response, "hasMore", False)):
            span_ms = range_end - range_start
            if span_ms < 60_000:
                self.fail(
                    "cTrader returned hasMore for a range shorter than one minute; "
                    "cannot safely split this response."
                )
                return
            midpoint = range_start + span_ms // 2
            left = (timeframe, range_start, midpoint)
            right = (timeframe, midpoint + 1, range_end)
            self.tasks[self.task_index:self.task_index + 1] = [left, right]
            self.log(
                f"cTrader hasMore=true; splitting {timeframe} batch into "
                "two smaller requests to avoid missing candles."
            )
            self.current_task = None
            reactor.callLater(self.settings.chunk_delay_seconds, self.request_next_task)
            return

        trendbars = list(getattr(response, "trendbar", []))
        now_utc = datetime.now(timezone.utc)
        converted = []

        try:
            for bar in trendbars:
                row = trendbar_to_row(
                    bar,
                    timeframe=timeframe,
                    symbol=self.symbol_name,
                    symbol_id=self.symbol_id,
                    timeframe_seconds=cfg["seconds"],
                    now_utc=now_utc,
                )
                if row is not None:
                    converted.append(row)
        except Exception as exc:
            self.handle_request_error(f"Invalid trendbar data: {exc}")
            return

        converted.sort(key=lambda r: r["_timestamp"])
        new_rows = []
        seen = self.seen_timestamps[timeframe]
        for row in converted:
            ts = row["_timestamp"]
            if ts in seen:
                continue
            seen.add(ts)
            row.pop("_timestamp", None)
            new_rows.append(row)

        self.append_rows(timeframe, new_rows)
        self.rows_written[timeframe] += len(new_rows)

        self.manifest["completed_chunks"].append({
            "timeframe": timeframe,
            "from_ms": self.current_task[1],
            "to_ms": self.current_task[2],
            "received": len(trendbars),
            "written": len(new_rows),
        })
        self.write_manifest()

        self.log(
            f"Batch completed: received={len(trendbars)}, "
            f"saved={len(new_rows)}; {timeframe} total={self.rows_written[timeframe]}"
        )

        self.task_index += 1
        reactor.callLater(self.settings.chunk_delay_seconds, self.request_next_task)

    def append_rows(self, timeframe: str, rows: list[dict]):
        if not rows:
            return
        path = RAW_DIR / f"EURUSD_{timeframe}.csv.gz"
        needs_header = not path.exists() or path.stat().st_size == 0
        with gzip.open(path, "at", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            if needs_header:
                writer.writeheader()
            writer.writerows(rows)

    def handle_request_error(self, message: str):
        self.cancel_timeout()
        self.log(message)

        if self.stage == "trendbars" and self.current_task is not None:
            if self.retry_count < self.settings.max_retries:
                self.retry_count += 1
                delay = min(2 ** self.retry_count, 20)
                self.log(
                    f"Retrying current batch ({self.retry_count}/"
                    f"{self.settings.max_retries}) after {delay}s."
                )
                reactor.callLater(delay, self.resend_current_task)
            else:
                self.fail(
                    "A historical batch failed after maximum retries. "
                    "Partial data will be uploaded as an artifact."
                )
        else:
            self.fail(message)

    def resend_current_task(self):
        if self.finished or self.failed or self.current_task is None:
            return
        timeframe, start_ms, end_ms = self.current_task
        request = ProtoOAGetTrendbarsReq()
        request.ctidTraderAccountId = int(self.account_id)
        request.symbolId = int(self.symbol_id)
      
