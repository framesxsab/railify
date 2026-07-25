"""Controlled-provider boundary. Default deployments intentionally have no connector."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol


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
