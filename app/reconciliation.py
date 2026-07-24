"""Deterministic station reconciliation without mutating source records."""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.data_contracts import Provenance, Station


class MatchStatus(StrEnum):
    MATCHED = "matched"
    REVIEW_REQUIRED = "review_required"
    UNMATCHED = "unmatched"


class SourceStationRecord(BaseModel):
    """An immutable station record exactly as represented by one source."""

    model_config = ConfigDict(frozen=True)

    source_record_id: str = Field(min_length=1)
    source_station_code: str = Field(min_length=1)
    source_name: str = Field(min_length=1)
    state_code: str | None = Field(default=None, pattern=r"^[A-Z]{2,3}$")
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    provenance: Provenance


class StationMatch(BaseModel):
    source_record_id: str
    status: MatchStatus
    canonical_station_code: str | None = None
    confidence: float = Field(ge=0, le=1)
    rationale: str


class ReconciliationReport(BaseModel):
    matches: list[StationMatch]

    @property
    def review_queue(self) -> list[StationMatch]:
        return [match for match in self.matches if match.status is not MatchStatus.MATCHED]


def normalize_station_name(name: str) -> str:
    """Return the narrow normal form used only for deterministic candidate lookup."""

    return re.sub(r"[^a-z0-9]+", "", name.casefold())


class StationReconciler:
    """Maps source-specific station identifiers to a canonical station registry."""

    def __init__(self, canonical_stations: list[Station]) -> None:
        self._by_code = {station.code: station for station in canonical_stations}
        if len(self._by_code) != len(canonical_stations):
            raise ValueError("canonical station codes must be unique")

        self._by_normalized_name: dict[str, list[Station]] = {}
        for station in canonical_stations:
            key = normalize_station_name(station.name)
            self._by_normalized_name.setdefault(key, []).append(station)

    def reconcile(self, source_record: SourceStationRecord) -> StationMatch:
        by_code = self._by_code.get(source_record.source_station_code.upper())
        if by_code is not None:
            return StationMatch(
                source_record_id=source_record.source_record_id,
                status=MatchStatus.MATCHED,
                canonical_station_code=by_code.code,
                confidence=1.0,
                rationale="exact source station code",
            )

        normalized_name = normalize_station_name(source_record.source_name)
        candidates = self._by_normalized_name.get(normalized_name, [])
        state_candidates = [
            station
            for station in candidates
            if source_record.state_code is not None
            and station.state.code == source_record.state_code
        ]
        if len(state_candidates) == 1:
            return StationMatch(
                source_record_id=source_record.source_record_id,
                status=MatchStatus.MATCHED,
                canonical_station_code=state_candidates[0].code,
                confidence=0.98,
                rationale="unique normalized station name and state",
            )
        if len(candidates) == 1:
            return StationMatch(
                source_record_id=source_record.source_record_id,
                status=MatchStatus.REVIEW_REQUIRED,
                canonical_station_code=candidates[0].code,
                confidence=0.75,
                rationale="unique normalized station name without matching state",
            )
        if candidates:
            return StationMatch(
                source_record_id=source_record.source_record_id,
                status=MatchStatus.REVIEW_REQUIRED,
                confidence=0.0,
                rationale="ambiguous normalized station name",
            )
        return StationMatch(
            source_record_id=source_record.source_record_id,
            status=MatchStatus.UNMATCHED,
            confidence=0.0,
            rationale="no canonical station candidate",
        )

    def reconcile_all(self, source_records: list[SourceStationRecord]) -> ReconciliationReport:
        return ReconciliationReport(matches=[self.reconcile(record) for record in source_records])
