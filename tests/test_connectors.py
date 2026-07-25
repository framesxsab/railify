from datetime import UTC, datetime, timedelta

import pytest

from app.connectors import (
    ConnectorState,
    ControlledEvent,
    EventBatch,
    ReplaySafeEventStore,
    default_connector_status,
    is_stale,
)


def test_default_connector_is_disabled_without_exposing_provider_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RAILIFY_CONTROLLED_CONNECTOR", raising=False)

    status = default_connector_status()

    assert status.state is ConnectorState.DISABLED
    assert status.provider is None
    assert "approved" in status.detail


def test_unknown_connector_is_unavailable_and_retries_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAILIFY_CONTROLLED_CONNECTOR", "example-provider")

    status = default_connector_status()

    assert status.state is ConnectorState.UNAVAILABLE
    assert status.provider == "example-provider"
    assert [status.retry_policy.delay_seconds(attempt) for attempt in (1, 2)] == [1, 2]
    with pytest.raises(ValueError):
        status.retry_policy.delay_seconds(3)


def test_replay_store_deduplicates_and_prunes_controlled_events() -> None:
    now = datetime(2026, 7, 25, tzinfo=UTC)
    store = ReplaySafeEventStore(retention=timedelta(minutes=30))
    fresh = ControlledEvent("event:1", now, {"private": "payload"})
    old = ControlledEvent("event:old", now - timedelta(minutes=31), {"private": "old"})

    assert store.ingest(EventBatch([fresh, fresh, old], cursor="cursor-1"), now) == 1
    assert list(store.events) == ["event:1"]
    assert store.ingest(EventBatch([fresh], cursor="cursor-2"), now) == 0
    assert is_stale(now - timedelta(minutes=31), now, timedelta(minutes=30))
    assert not is_stale(now, now, timedelta(minutes=30))


def test_retention_configuration_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAILIFY_CONTROLLED_RETENTION_MINUTES", "0")

    with pytest.raises(RuntimeError, match="between 1 and 1440"):
        default_connector_status()
