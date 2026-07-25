# ADR 0001: start as a modular monolith

## Decision

Use one FastAPI deployment with clear domain modules and PostgreSQL/PostGIS as
the canonical import store. Serve immutable NetworkX graph snapshots in the
request path.

## Why

Phase 0 needs reproducibility and contributor usability, not distributed-system
operations. This avoids premature Neo4j, queues, cache, and service mesh work.

## Revisit when

Measured routing/analytics workloads fail published latency or throughput goals,
or ingestion/training cannot complete outside request handling.
