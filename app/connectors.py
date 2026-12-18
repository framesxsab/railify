"""Controlled-provider boundary and pluggable Phase 3 junction board providers."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class ConnectorState(StrEnum):
    DISABLED = "disabled"
    HEALTHY = "healthy"
    STALE = "stale"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ControlledEvent:
    """Provider payload stays inside the connector boundary and is never a public response."""

    event_id: str
    observed_at: datetime
    payload: dict[str, object]


@dataclass(frozen=True)
class EventBatch:
    events: list[ControlledEvent]
    cursor: str | None


class ControlledConnector(Protocol):
    name: str

    def fetch(self, cursor: str | None) -> EventBatch: ...


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    initial_delay_seconds: int = 1
    max_delay_seconds: int = 30

    def delay_seconds(self, failed_attempt: int) -> int:
        if not 1 <= failed_attempt < self.max_attempts:
            raise ValueError("failed attempt must have another permitted retry")
        delay = self.initial_delay_seconds * 2 ** (failed_attempt - 1)
        return delay if delay <= self.max_delay_seconds else self.max_delay_seconds


@dataclass
class ReplaySafeEventStore:
    """Process-local store for a future approved worker; payloads expire by retention policy."""

    retention: timedelta
    events: dict[str, ControlledEvent] = field(default_factory=dict)

    def ingest(self, batch: EventBatch, now: datetime) -> int:
        self.prune(now)
        cutoff = now - self.retention
        accepted = 0
        for event in batch.events:
            if event.observed_at >= cutoff and event.event_id not in self.events:
                self.events[event.event_id] = event
                accepted += 1
        return accepted

    def prune(self, now: datetime) -> None:
        cutoff = now - self.retention
        self.events = {
            event_id: event
            for event_id, event in self.events.items()
            if event.observed_at >= cutoff
        }


@dataclass(frozen=True)
class ConnectorStatus:
    state: ConnectorState
    provider: str | None
    retention_minutes: int
    retry_policy: RetryPolicy
    detail: str
    last_success_at: datetime | None = None


def default_connector_status() -> ConnectorStatus:
    """Return status without loading credentials or exposing controlled provider data."""

    requested_provider = os.getenv("RAILIFY_CONTROLLED_CONNECTOR", "none").strip()
    retention_minutes = int(os.getenv("RAILIFY_CONTROLLED_RETENTION_MINUTES", "60"))
    if retention_minutes < 1 or retention_minutes > 1_440:
        raise RuntimeError("RAILIFY_CONTROLLED_RETENTION_MINUTES must be between 1 and 1440")
    if requested_provider in {"", "none"}:
        return ConnectorStatus(
            state=ConnectorState.DISABLED,
            provider=None,
            retention_minutes=retention_minutes,
            retry_policy=RetryPolicy(),
            detail="No approved controlled-data connector is configured.",
        )
    return ConnectorStatus(
        state=ConnectorState.UNAVAILABLE,
        provider=requested_provider,
        retention_minutes=retention_minutes,
        retry_policy=RetryPolicy(),
        detail="Requested connector has no approved Railify provider integration.",
    )


def is_stale(last_success_at: datetime, now: datetime, retention: timedelta) -> bool:
    return now - last_success_at > retention


def utc_now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# Phase 3: Pluggable Junction Board Providers & Per-Source Circuit Breaker
# ---------------------------------------------------------------------------


class ConnectorDisabledError(RuntimeError):
    """Raised when an HTTP live connector is invoked while disabled by config."""


class CircuitOpenError(RuntimeError):
    """Raised when a per-source circuit breaker is OPEN and rejects calls."""


class ConnectorPayloadError(RuntimeError):
    """Raised when an upstream board payload fails schema validation."""


class ConnectorUpstreamError(RuntimeError):
    """Raised when an upstream HTTP junction board fails transport or returns HTTP >= 400."""


_AUTH_SECRET_RE = re.compile(
    r"(?i)\b(bearer|token|api[_-]?key)\s*[:= ]\s*[^\s,;\"'&]+"
)
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:api_key|apikey|token|access_token|secret)=)[^&#\s]+"
)


def redact_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    """Scrub API keys, bearer tokens, and secret query parameters from logs/errors."""

    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _AUTH_SECRET_RE.sub(lambda m: f"{m.group(1)} [REDACTED]", cleaned)
    cleaned = _QUERY_SECRET_RE.sub(lambda m: f"{m.group(1)}[REDACTED]", cleaned)
    return cleaned


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Per-source circuit breaker supporting CLOSED -> OPEN -> HALF_OPEN -> CLOSED."""

    def __init__(
        self,
        source: str,
        *,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 60.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if recovery_timeout_seconds <= 0.0:
            raise ValueError("recovery_timeout_seconds must be > 0")
        if half_open_max_calls < 1:
            raise ValueError("half_open_max_calls must be >= 1")

        self.source = source
        self.failure_threshold = failure_threshold
        self.recovery_timeout_seconds = recovery_timeout_seconds
        self.half_open_max_calls = half_open_max_calls
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._half_open_inflight = 0

    def current_state(self, now: float | None = None) -> CircuitState:
        current = self._clock() if now is None else now
        if self._state is CircuitState.OPEN and self._opened_at is not None:
            if (current - self._opened_at) >= self.recovery_timeout_seconds:
                self._state = CircuitState.HALF_OPEN
                self._half_open_inflight = 0
        return self._state

    def allow_request(self, now: float | None = None) -> bool:
        state = self.current_state(now)
        if state is CircuitState.CLOSED:
            return True
        if state is CircuitState.OPEN:
            return False
        if self._half_open_inflight < self.half_open_max_calls:
            self._half_open_inflight += 1
            return True
        return False

    def record_success(self) -> None:
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at = None
        self._half_open_inflight = 0

    def record_failure(self, now: float | None = None) -> None:
        current = self._clock() if now is None else now
        state = self.current_state(current)
        if state is CircuitState.HALF_OPEN:
            self._state = CircuitState.OPEN
            self._opened_at = current
            self._half_open_inflight = 0
            self._consecutive_failures = self.failure_threshold
            return

        self._consecutive_failures += 1
        if self._consecutive_failures >= self.failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at = current
            self._half_open_inflight = 0


class JunctionBoardEntry(BaseModel):
    """Single arrival/departure/pass entry on a live station junction board."""

    train_number: str = Field(pattern=r"^\d{5}$")
    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    event_type: Literal["arr", "dep", "pass"]
    observed_at: str
    delay_min: int = Field(ge=-120, le=2_880)
    source: str = Field(default="junction_board_sweep", min_length=1, max_length=64)
    confidence: str = Field(default="confirmed", min_length=1, max_length=64)

    @field_validator("observed_at")
    @classmethod
    def validate_observed_at(cls, value: str) -> str:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("observed_at must include timezone offset")
        return value

    def observed_dt(self) -> datetime:
        return datetime.fromisoformat(self.observed_at)


class JunctionBoardPayload(BaseModel):
    """Validated station board snapshot returned by any JunctionBoardProvider."""

    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    swept_at: str
    provider: str = Field(min_length=1, max_length=64)
    entries: list[JunctionBoardEntry]

    @field_validator("swept_at")
    @classmethod
    def validate_swept_at(cls, value: str) -> str:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("swept_at must include timezone offset")
        return value


class JunctionBoardProvider(Protocol):
    """Pluggable provider interface for fetching junction station boards."""

    name: str
    source: str

    def fetch_board(self, station_code: str, as_of: datetime) -> JunctionBoardPayload: ...


class ReplayJunctionBoardProvider:
    """Deterministic offline provider backed by fixture entries for tests and demo playback."""

    name = "replay_junction_board"

    def __init__(
        self,
        boards_by_station: Mapping[str, Sequence[JunctionBoardEntry]] | None = None,
        *,
        source: str = "junction_board_replay",
        causal: bool = True,
    ) -> None:
        self.source = source
        self.causal = causal
        self._boards: dict[str, list[JunctionBoardEntry]] = {
            code.upper(): list(entries) for code, entries in (boards_by_station or {}).items()
        }

    @classmethod
    def from_json_file(
        cls,
        path: Path,
        *,
        source: str = "junction_board_replay",
        causal: bool = True,
    ) -> ReplayJunctionBoardProvider:
        raw = json.loads(path.read_text(encoding="utf-8"))
        boards: dict[str, list[JunctionBoardEntry]] = {}
        for station_code, entries in raw.items():
            boards[station_code.upper()] = [
                JunctionBoardEntry.model_validate(item) for item in entries
            ]
        return cls(boards, source=source, causal=causal)

    def fetch_board(self, station_code: str, as_of: datetime) -> JunctionBoardPayload:
        code = station_code.upper()
        entries = list(self._boards.get(code, ()))
        if self.causal:
            entries = [entry for entry in entries if entry.observed_dt() <= as_of]
        return JunctionBoardPayload(
            station_code=code,
            swept_at=as_of.isoformat(),
            provider=self.name,
            entries=entries,
        )


class RailifyStandardV1Entry(BaseModel):
    """Strict v1 entry schema forbidding undocumented payload fields."""

    model_config = ConfigDict(extra="forbid")

    train_number: str = Field(pattern=r"^\d{5}$")
    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    event_type: Literal["arr", "dep", "pass"]
    observed_at: str
    delay_min: int = Field(ge=-120, le=2_880)
    source: str = Field(default="junction_board_sweep", min_length=1, max_length=64)
    confidence: str = Field(default="confirmed", min_length=1, max_length=64)

    @field_validator("observed_at")
    @classmethod
    def validate_observed_at(cls, value: str) -> str:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("observed_at must include timezone offset")
        return value


class RailifyStandardV1Payload(BaseModel):
    """Strict railify_standard_v1 upstream junction-board payload contract."""

    model_config = ConfigDict(extra="forbid")

    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    swept_at: str
    provider: str = Field(min_length=1, max_length=64)
    entries: list[RailifyStandardV1Entry]

    @field_validator("swept_at")
    @classmethod
    def validate_swept_at(cls, value: str) -> str:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("swept_at must include timezone offset")
        return value


def parse_railify_standard_v1(raw_bytes: bytes) -> JunctionBoardPayload:
    """Validate strict railify_standard_v1 JSON bytes into canonical JunctionBoardPayload."""

    strict_payload = RailifyStandardV1Payload.model_validate_json(raw_bytes)
    return JunctionBoardPayload(
        station_code=strict_payload.station_code,
        swept_at=strict_payload.swept_at,
        provider=strict_payload.provider,
        entries=[
            JunctionBoardEntry.model_validate(entry.model_dump())
            for entry in strict_payload.entries
        ],
    )


JunctionBoardAdapter = Callable[[bytes], JunctionBoardPayload]
JUNCTION_ADAPTERS: dict[str, JunctionBoardAdapter] = {
    "railify_standard_v1": parse_railify_standard_v1,
}


def _default_http_transport(url: str, timeout_seconds: float) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "Railify-Sweeper/0.1"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return bytes(response.read())


class HttpJunctionBoardProvider:
    """Env-gated HTTP board provider with adapter parsing, auth redaction, and circuit breaker."""

    name = "http_junction_board"

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        source: str = "junction_board_http",
        adapter: str | None = None,
        api_key: str | None = None,
        auth_header: str | None = None,
        retry_policy: RetryPolicy | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        transport: Callable[[str, float], bytes] | None = None,
        http_transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if enabled is None:
            raw_enabled = os.getenv("RAILIFY_LIVE_JUNCTION_HTTP_ENABLED", "false").strip().lower()
            enabled = raw_enabled in {"1", "true", "yes", "on"}
        if base_url is None:
            base_url = os.getenv("RAILIFY_LIVE_JUNCTION_BASE_URL", "").strip()
        if timeout_seconds is None:
            timeout_seconds = float(os.getenv("RAILIFY_LIVE_JUNCTION_TIMEOUT_SECONDS", "5.0"))
        if adapter is None:
            adapter = os.getenv("RAILIFY_LIVE_JUNCTION_ADAPTER", "railify_standard_v1").strip()
        if api_key is None:
            env_key = os.getenv("RAILIFY_LIVE_JUNCTION_API_KEY", "").strip()
            api_key = env_key or None
        if auth_header is None:
            auth_header = (
                os.getenv("RAILIFY_LIVE_JUNCTION_AUTH_HEADER", "Authorization").strip()
                or "Authorization"
            )

        resolved_adapter = adapter or "railify_standard_v1"
        if resolved_adapter not in JUNCTION_ADAPTERS:
            raise ValueError(f"Unsupported junction board adapter: {resolved_adapter}")

        self.enabled = enabled
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = max(0.5, min(30.0, timeout_seconds))
        self.source = source
        self.adapter_name = resolved_adapter
        self._adapter_fn = JUNCTION_ADAPTERS[resolved_adapter]
        self._api_key = api_key
        self.auth_header = auth_header
        self.retry_policy = retry_policy or RetryPolicy(
            max_attempts=3, initial_delay_seconds=1, max_delay_seconds=8
        )
        self.circuit_breaker = circuit_breaker or CircuitBreaker(source)
        self._transport = transport
        self._http_transport = http_transport
        self._sleep_fn = sleep_fn

    def __repr__(self) -> str:
        has_key = bool(self._api_key)
        return (
            f"HttpJunctionBoardProvider(enabled={self.enabled!r}, "
            f"adapter={self.adapter_name!r}, source={self.source!r}, has_api_key={has_key!r})"
        )

    def _secrets(self) -> tuple[str, ...]:
        return (self._api_key,) if self._api_key else ()

    def _fetch_bytes(self, url: str) -> bytes:
        if self._transport is not None:
            return self._transport(url, self.timeout_seconds)

        headers = {
            "Accept": "application/json",
            "User-Agent": "Railify-Sweeper/1.0",
        }
        if self._api_key:
            headers[self.auth_header] = self._api_key

        with httpx.Client(
            transport=self._http_transport,
            timeout=self.timeout_seconds,
        ) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            return response.content

    def fetch_board(self, station_code: str, as_of: datetime) -> JunctionBoardPayload:
        if not self.enabled or not self.base_url:
            raise ConnectorDisabledError(
                "HttpJunctionBoardProvider is disabled by default "
                "(set RAILIFY_LIVE_JUNCTION_HTTP_ENABLED=true and RAILIFY_LIVE_JUNCTION_BASE_URL)"
            )
        if not self.circuit_breaker.allow_request():
            raise CircuitOpenError(f"circuit breaker open for source {self.source}")

        code = station_code.upper()
        query = urlencode({"station_code": code, "as_of": as_of.isoformat()})
        url = f"{self.base_url}/boards/{code}?{query}"
        secrets = self._secrets()

        last_error: Exception | None = None
        for attempt in range(1, self.retry_policy.max_attempts + 1):
            try:
                raw_bytes = self._fetch_bytes(url)
                payload = self._adapter_fn(raw_bytes)
                if payload.station_code != code:
                    raise ConnectorPayloadError(
                        f"station_code mismatch: expected {code}, got {payload.station_code}"
                    )
                self.circuit_breaker.record_success()
                return payload
            except ConnectorPayloadError as exc:
                last_error = ConnectorPayloadError(redact_secrets(str(exc), secrets))
            except (ValidationError, json.JSONDecodeError, ValueError) as exc:
                safe_msg = redact_secrets(str(exc), secrets)
                last_error = ConnectorPayloadError(f"invalid junction board payload: {safe_msg}")
            except httpx.HTTPStatusError as exc:
                safe_body = redact_secrets(exc.response.text[:256], secrets)
                last_error = ConnectorUpstreamError(
                    f"upstream junction board HTTP {exc.response.status_code}: {safe_body}"
                )
            except (
                httpx.HTTPError,
                urllib.error.URLError,
                TimeoutError,
                OSError,
                RuntimeError,
            ) as exc:
                safe_msg = redact_secrets(str(exc), secrets)
                last_error = ConnectorUpstreamError(
                    f"upstream junction board request failed ({type(exc).__name__}): {safe_msg}"
                )

            if attempt < self.retry_policy.max_attempts:
                self._sleep_fn(float(self.retry_policy.delay_seconds(attempt)))

        self.circuit_breaker.record_failure()
        assert last_error is not None
        raise last_error
