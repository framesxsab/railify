"""Station-board sweeper with multi-day instance matching, idempotency, and audit rows."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import CursorResult, delete, or_, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.connectors import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    ConnectorDisabledError,
    JunctionBoardEntry,
    JunctionBoardProvider,
)
from app.persistence import RunEventRow, StationBoardSweepRow, SweeperLeaseRow
from app.radar_contracts import RunEvent, SweeperState, TrainRunInstance
from app.radar_engine import IST, RadarEngine, RunRecord, StopRecord

SWEEPER_LOGGER = logging.getLogger("railify.sweeper")

SweepStatus = Literal["ok", "degraded", "circuit_open", "disabled", "error"]
DEFAULT_JUNCTION_HUBS: tuple[str, ...] = (
    "NDLS",
    "CNB",
    "PRYJ",
    "HWH",
    "CSMT",
    "SBC",
    "MAS",
    "SVDK",
    "BZA",
    "BRC",
    "PUNE",
    "LKO",
)
AUDIT_LOG_MAX = 500


class StationBoardSweepRecord(BaseModel):
    """Audit record for a single station-board sweep attempt."""

    id: str
    station_code: str
    swept_at: str
    source: str
    provider: str
    latency_ms: float = Field(ge=0.0)
    trains_captured_count: int = Field(ge=0)
    trains_updated: int = Field(ge=0)
    status: SweepStatus
    error_code: str | None = None
    payload_checksum: str


def observed_bucket(observed_ts: datetime, bucket_minutes: int = 5) -> str:
    """Floor an observed timestamp to an IST bucket string for sweep deduplication."""

    if bucket_minutes < 1:
        raise ValueError("bucket_minutes must be >= 1")
    ist_dt = observed_ts.astimezone(IST)
    floored_min = (ist_dt.minute // bucket_minutes) * bucket_minutes
    floored = ist_dt.replace(minute=floored_min, second=0, microsecond=0)
    return floored.isoformat()


def idempotency_key(
    run_id: str,
    station_code: str,
    event_type: str,
    source: str,
    bucket: str,
) -> tuple[str, str, str, str, str]:
    return (run_id, station_code, event_type, source, bucket)


def resolve_run_instance(
    entry: JunctionBoardEntry,
    stops: Sequence[StopRecord],
    candidate_runs: Sequence[RunRecord],
    *,
    min_window_hours: float = -4.0,
    max_window_hours: float = 24.0,
) -> TrainRunInstance | None:
    """Match board entry to unique run instance whose stop is nearest in [-4h, +24h]."""

    matching_stop = next(
        (stop for stop in stops if stop.station_code == entry.station_code),
        None,
    )
    if matching_stop is None:
        return None

    if entry.event_type == "dep":
        stop_offset_min = (
            matching_stop.dep_offset_min
            if matching_stop.dep_offset_min is not None
            else matching_stop.arr_offset_min
        )
    else:
        stop_offset_min = (
            matching_stop.arr_offset_min
            if matching_stop.arr_offset_min is not None
            else matching_stop.dep_offset_min
        )
    if stop_offset_min is None:
        return None

    observed_ist = entry.observed_dt().astimezone(IST)
    best_run: RunRecord | None = None
    best_abs_sec = float("inf")

    for run in candidate_runs:
        if run.train_number != entry.train_number or run.status == "cancelled":
            continue
        day0 = datetime.fromisoformat(f"{run.start_date_ist}T00:00:00+05:30")
        scheduled_ist = day0 + timedelta(minutes=stop_offset_min)
        delta_hours = (observed_ist - scheduled_ist).total_seconds() / 3600.0
        if min_window_hours <= delta_hours <= max_window_hours:
            abs_sec = abs((observed_ist - scheduled_ist).total_seconds())
            if abs_sec < best_abs_sec or (
                abs_sec == best_abs_sec
                and best_run is not None
                and run.start_date_ist < best_run.start_date_ist
            ):
                best_abs_sec = abs_sec
                best_run = run

    return (
        best_run
        if best_run is None or isinstance(best_run, TrainRunInstance)
        else best_run.to_model()
    )


class JunctionSweeper:
    """Polls pluggable junction board providers and reconciles runs idempotently."""

    def __init__(
        self,
        engine: RadarEngine,
        provider: JunctionBoardProvider,
        *,
        circuit_breaker: CircuitBreaker | None = None,
        db_engine: Engine | None = None,
        bucket_minutes: int = 5,
        event_retention_hours: float = 48.0,
    ) -> None:
        self.engine = engine
        self.provider = provider
        provider_breaker = getattr(provider, "circuit_breaker", None)
        self.circuit_breaker: CircuitBreaker = (
            circuit_breaker
            if circuit_breaker is not None
            else (
                provider_breaker
                if isinstance(provider_breaker, CircuitBreaker)
                else CircuitBreaker(provider.source)
            )
        )
        self.db_engine = db_engine
        self.bucket_minutes = bucket_minutes
        self.event_retention_hours = max(1.0, event_retention_hours)
        self.audit_log: deque[StationBoardSweepRecord] = deque(maxlen=AUDIT_LOG_MAX)
        self.last_sweep_monotonic: float | None = None
        self.last_sweep_at: datetime | None = None
        self.last_status: SweepStatus | None = None

    def sweeper_state(self) -> SweeperState:
        state = self.circuit_breaker.current_state()
        if state is CircuitState.OPEN or (
            state is not CircuitState.CLOSED and self.last_status == "circuit_open"
        ):
            return "degraded_circuit_open"
        return "healthy"

    def _record_audit(self, record: StationBoardSweepRecord) -> None:
        self.last_sweep_monotonic = time.monotonic()
        self.last_sweep_at = datetime.fromisoformat(record.swept_at)
        self.last_status = record.status
        self.audit_log.append(record)
        if self.db_engine is None:
            return
        with Session(self.db_engine) as session, session.begin():
            session.add(
                StationBoardSweepRow(
                    id=record.id,
                    station_code=record.station_code,
                    swept_at=record.swept_at,
                    source=record.source,
                    provider=record.provider,
                    latency_ms=record.latency_ms,
                    trains_captured_count=record.trains_captured_count,
                    trains_updated=record.trains_updated,
                    status=record.status,
                    error_code=record.error_code,
                    payload_checksum=record.payload_checksum,
                )
            )

    def _persist_event_if_configured(self, event: RunEvent, bucket: str) -> bool:
        if self.db_engine is None:
            return True
        with Session(self.db_engine) as session:
            try:
                with session.begin():
                    existing = session.scalar(
                        select(RunEventRow.id).where(
                            RunEventRow.train_number == event.train_number,
                            RunEventRow.start_date_ist == event.start_date_ist,
                            RunEventRow.station_code == event.station_code,
                            RunEventRow.event_type == event.event_type,
                            RunEventRow.source == event.source,
                            RunEventRow.observed_bucket == bucket,
                        )
                    )
                    if existing is not None:
                        return False
                    session.add(
                        RunEventRow(
                            id=event.id,
                            train_number=event.train_number,
                            start_date_ist=event.start_date_ist,
                            station_code=event.station_code,
                            event_type=event.event_type,
                            observed_at=event.observed_at,
                            observed_bucket=bucket,
                            delay_min=event.delay_min,
                            source=event.source,
                            confidence=event.confidence,
                        )
                    )
                return True
            except IntegrityError:
                session.rollback()
                return False

    def sweep_station(
        self,
        station_code: str,
        as_of: datetime | None = None,
    ) -> StationBoardSweepRecord:
        code = station_code.upper()
        sweep_ts = (as_of or self.engine.reference_time_ist).astimezone(IST)
        started = time.perf_counter()
        provider_owns_breaker = (
            getattr(self.provider, "circuit_breaker", None) is self.circuit_breaker
        )

        if not provider_owns_breaker and not self.circuit_breaker.allow_request():
            record = StationBoardSweepRecord(
                id=f"sweep-{uuid4().hex[:16]}",
                station_code=code,
                swept_at=sweep_ts.isoformat(),
                source=self.provider.source,
                provider=self.provider.name,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                trains_captured_count=0,
                trains_updated=0,
                status="circuit_open",
                error_code="circuit_open",
                payload_checksum=hashlib.sha256(b"").hexdigest(),
            )
            self._record_audit(record)
            return record

        try:
            payload = self.provider.fetch_board(code, sweep_ts)
        except ConnectorDisabledError:
            record = StationBoardSweepRecord(
                id=f"sweep-{uuid4().hex[:16]}",
                station_code=code,
                swept_at=sweep_ts.isoformat(),
                source=self.provider.source,
                provider=self.provider.name,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                trains_captured_count=0,
                trains_updated=0,
                status="disabled",
                error_code="connector_disabled",
                payload_checksum=hashlib.sha256(b"").hexdigest(),
            )
            self._record_audit(record)
            return record
        except CircuitOpenError:
            record = StationBoardSweepRecord(
                id=f"sweep-{uuid4().hex[:16]}",
                station_code=code,
                swept_at=sweep_ts.isoformat(),
                source=self.provider.source,
                provider=self.provider.name,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                trains_captured_count=0,
                trains_updated=0,
                status="circuit_open",
                error_code="circuit_open",
                payload_checksum=hashlib.sha256(b"").hexdigest(),
            )
            self._record_audit(record)
            return record
        except Exception as exc:
            # Avoid double-recording if provider already tripped its own breaker
            if getattr(self.provider, "circuit_breaker", None) is not self.circuit_breaker:
                self.circuit_breaker.record_failure()
            record = StationBoardSweepRecord(
                id=f"sweep-{uuid4().hex[:16]}",
                station_code=code,
                swept_at=sweep_ts.isoformat(),
                source=self.provider.source,
                provider=self.provider.name,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                trains_captured_count=0,
                trains_updated=0,
                status="error",
                error_code=type(exc).__name__,
                payload_checksum=hashlib.sha256(b"").hexdigest(),
            )
            self._record_audit(record)
            return record

        if getattr(self.provider, "circuit_breaker", None) is not self.circuit_breaker:
            self.circuit_breaker.record_success()

        checksum = hashlib.sha256(
            json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode("utf-8")
        ).hexdigest()

        trains_updated = 0
        for entry in payload.entries:
            if entry.station_code != code:
                continue
            stops = self.engine.stops.get(entry.train_number)
            candidates = self.engine.runs.get(entry.train_number)
            if not stops or not candidates:
                continue
            matched_run = resolve_run_instance(entry, stops, candidates)
            if matched_run is None:
                continue

            run_id = f"{matched_run.train_number}:{matched_run.start_date_ist}"
            bucket = observed_bucket(entry.observed_dt(), self.bucket_minutes)
            idem_key = idempotency_key(
                run_id, entry.station_code, entry.event_type, entry.source, bucket
            )
            ev_id = "ev-" + hashlib.sha256("|".join(idem_key).encode("utf-8")).hexdigest()[:16]
            event = RunEvent(
                id=ev_id,
                train_number=matched_run.train_number,
                start_date_ist=matched_run.start_date_ist,
                station_code=entry.station_code,
                event_type=entry.event_type,
                observed_at=entry.observed_at,
                delay_min=entry.delay_min,
                source=entry.source,
                confidence=entry.confidence,
            )
            if self.engine.ingest_run_event(event, idempotency_key=idem_key):
                if self._persist_event_if_configured(event, bucket):
                    trains_updated += 1

        if trains_updated > 0:
            self.engine.evict_stale_events(
                as_of=sweep_ts, max_age_hours=self.event_retention_hours
            )

        record = StationBoardSweepRecord(
            id=f"sweep-{uuid4().hex[:16]}",
            station_code=code,
            swept_at=sweep_ts.isoformat(),
            source=self.provider.source,
            provider=self.provider.name,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
            trains_captured_count=len(payload.entries),
            trains_updated=trains_updated,
            status="ok",
            error_code=None,
            payload_checksum=checksum,
        )
        self._record_audit(record)
        return record

    def sweep_all(
        self,
        station_codes: Sequence[str],
        as_of: datetime | None = None,
    ) -> list[StationBoardSweepRecord]:
        records: list[StationBoardSweepRecord] = []
        for code in station_codes:
            rec = self.sweep_station(code, as_of=as_of)
            records.append(rec)
            if rec.status in {"circuit_open", "disabled"}:
                break
        sweep_ref = (as_of or self.engine.reference_time_ist).astimezone(IST)
        self.engine.evict_stale_events(
            as_of=sweep_ref, max_age_hours=self.event_retention_hours
        )
        return records


class SweeperLeaseManager:
    """Database-backed distributed lease preventing duplicate multi-worker sweeps."""

    def __init__(
        self,
        db_engine: Engine,
        *,
        lease_key: str = "junction_sweeper_default",
        holder_id: str | None = None,
        lease_ttl_seconds: int = 120,
    ) -> None:
        self.db_engine = db_engine
        self.lease_key = lease_key
        self.holder_id = (
            holder_id
            or f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"
        )
        self.lease_ttl_seconds = max(5, lease_ttl_seconds)

    def try_acquire(self, *, now: datetime | None = None) -> bool:
        now_utc = (now or datetime.now(UTC)).astimezone(UTC)
        now_iso = now_utc.isoformat()
        exp_iso = (now_utc + timedelta(seconds=self.lease_ttl_seconds)).isoformat()

        with Session(self.db_engine) as session:
            try:
                with session.begin():
                    stmt = (
                        update(SweeperLeaseRow)
                        .where(
                            SweeperLeaseRow.lease_key == self.lease_key,
                            or_(
                                SweeperLeaseRow.holder_id == self.holder_id,
                                SweeperLeaseRow.expires_at <= now_iso,
                            ),
                        )
                        .values(
                            holder_id=self.holder_id,
                            acquired_at=now_iso,
                            expires_at=exp_iso,
                            updated_at=now_iso,
                        )
                    )
                    res = cast(CursorResult[Any], session.execute(stmt))
                    if res.rowcount == 1:
                        return True
                    existing = session.get(SweeperLeaseRow, self.lease_key)
                    if existing is None:
                        session.add(
                            SweeperLeaseRow(
                                lease_key=self.lease_key,
                                holder_id=self.holder_id,
                                acquired_at=now_iso,
                                expires_at=exp_iso,
                                updated_at=now_iso,
                            )
                        )
                        return True
                    return False
            except IntegrityError:
                session.rollback()
                return False

    def release(self) -> None:
        with Session(self.db_engine) as session, session.begin():
            session.execute(
                delete(SweeperLeaseRow).where(
                    SweeperLeaseRow.lease_key == self.lease_key,
                    SweeperLeaseRow.holder_id == self.holder_id,
                )
            )


class BackgroundSweeperService:
    """Env-gated background sweeper loop coordinated via SweeperLeaseManager."""

    def __init__(
        self,
        sweeper: JunctionSweeper,
        lease_manager: SweeperLeaseManager,
        station_codes: Sequence[str],
        *,
        interval_seconds: float = 300.0,
        stations_per_tick: int | None = None,
        as_of_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.sweeper = sweeper
        self.lease_manager = lease_manager
        self.station_codes = tuple(code.strip().upper() for code in station_codes if code.strip())
        self.interval_seconds = max(1.0, interval_seconds)
        self.stations_per_tick = (
            max(1, min(stations_per_tick, len(self.station_codes)))
            if stations_per_tick is not None and self.station_codes
            else None
        )
        self._as_of_fn = as_of_fn
        self._rotation_index = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _next_batch(self) -> tuple[str, ...]:
        if not self.station_codes:
            return ()
        n = len(self.station_codes)
        count = self.stations_per_tick if self.stations_per_tick is not None else n
        batch = tuple(
            self.station_codes[(self._rotation_index + offset) % n]
            for offset in range(count)
        )
        self._rotation_index = (self._rotation_index + (self.stations_per_tick or 1)) % n
        return batch

    def telemetry(self) -> tuple[SweeperState, float | None]:
        state = self.sweeper.sweeper_state()
        last_mono = self.sweeper.last_sweep_monotonic
        age_sec = (
            round(max(0.0, time.monotonic() - last_mono), 1)
            if last_mono is not None
            else None
        )
        return state, age_sec

    def run_once(self, *, now: datetime | None = None) -> list[StationBoardSweepRecord] | None:
        if not self.lease_manager.try_acquire(now=now):
            SWEEPER_LOGGER.info(
                "sweeper_lease_held_by_other_worker key=%s",
                self.lease_manager.lease_key,
            )
            return None
        batch = self._next_batch()
        sweep_as_of = self._as_of_fn() if self._as_of_fn is not None else None
        return self.sweeper.sweep_all(batch, as_of=sweep_as_of)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception:  # pragma: no cover - defensive worker guard
                SWEEPER_LOGGER.exception("background_sweeper_tick_failed")
            self._stop_event.wait(self.interval_seconds)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="railify-junction-sweeper",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        try:
            self.lease_manager.release()
        except Exception:  # pragma: no cover - shutdown cleanup
            pass
