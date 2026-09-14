# Phase completion audit

This ledger distinguishes implemented code from exit-gate proof. A later phase
does not waive an earlier gate.

| Phase | Current evidence | Exit-gate state |
|---|---|---|
| 0 | Reproducible API/UI, Compose, governance, CI lint/type/test/audit/image build | Implemented locally; public vulnerability-reporting path remains unavailable while the repository is private |
| 1 | Versioned contracts, bounded OSM fixture, validation, provenance, deterministic import | Met for the declared demo corridor |
| 2 | Reconciliation, checksum-pinned graph builder, OSM station review queue, reviewed-master importer, canonical PostGIS schema | Pipeline implemented; national run and authoritative station-master coverage proof missing |
| 3 | Bounded search/profile/nearby/routes/alternatives/metrics, errors, telemetry, local p95 benchmark | Met only for the declared fixture and hardware |
| 4 | API-backed MapLibre explorer, accessibility audit, rendered route/scenario smoke, and static-only Chrome acceptance | Local implementation met; deployed public Alpha proof missing |
| 5 | Versioned schedule/history/capacity contracts and reproducible synthetic analytics | Met for the redistributable synthetic fixture |
| 6 | Credential boundary, replay safety, retention, retry, staleness/status degradation | Boundary met; no provider integration is allowed until a provider is approved |
| 7 | Time-ordered hourly station/section features, median/rolling/boosting evaluation, zone/horizon MAE, error bins, model card, and approved immutable registry transitions | Met for synthetic evaluation; metric gate passes but no model is active or released |
| 8 | Immutable bounded new-train, maintenance, and new-link scenarios with guardrails | Met for fixture scenarios |
| 9 | Locked build, dependency and full-history secret scans, CI PostGIS migration/import/materialization, local PostGIS dump/restore proof, security/a11y audits, runbooks, SBOM process, SLO targets, live verifier | Partial: public deployment, target-host restore, rollback, deployed monitoring, independent acceptance, and licence review remain |

## Completion blockers outside this checkout

- a licence-reviewed authoritative station master and pinned national network
  extract;
- an approved controlled operational-data provider and permission terms;
- an approved deployment hostname, TLS/edge configuration, and monitoring;
- independent Indian Railways domain, safety, security, and acceptance review.

Railify must not claim national fidelity or operational approval until those
items have recorded evidence.
