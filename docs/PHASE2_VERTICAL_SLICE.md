# Phase 2 Specification: Dual-Corridor Vertical Slice (Live Radar & Trackside Intelligence)

This specification defines the audited schema, monotonic schedule math, causal as-of position engine, and API contracts for Phase 2 of Railify's schedule-first, live rail intelligence & trackside spotter platform.

## 1. Mandatory Phase 2 Invariants

1. **Explicit Leg-to-Section Mapping (`train_route_legs`):**
   Every precomputed train leg `(train_number, from_seq, to_seq)` explicitly stores its ordered `section_ids` chain, `start_cum_km`, `end_cum_km`, simplified curved `geom` (`LINESTRING 4326`), and `vertex_cum_km` aligned 1:1 with vertices. `section_live_state` aggregates active train counts and mean delay directly from active leg `section_ids` without spatial reverse-joins.
2. **Monotonic Schedule Math (`train_template_stops`):**
   Stop times are stored as integer minutes since Day-0 `00:00 IST` (`arr_offset_min`, `dep_offset_min`, e.g., Day 2 `01:15` = `1515`), alongside `is_halt` (distinguishing commercial halts from non-halt passing stations) and `min_halt_min` (for dwell compression when running late). This eliminates midnight-rollover edge cases in `position_at()`, time-scrubbing, and multi-day concurrent instance queries.
3. **Causal As-Of Pure `position_at()` + Dwell Compression + Honest Uncertainty:**
   - `position_at(template, stops, leg_geoms, run_instance, run_events, query_ts_ist)` strictly filters `run_events` to `observed_at <= query_ts_ist` so `-12h` replay is causally accurate and never leaks future delay updates.
   - Motion uses an S-curve (ease-in / cruise / ease-out) profile between commercial halts (`is_halt=True`) while cruising smoothly through non-halt passing stations (`is_halt=False`).
   - Late arrivals at halts absorb slack down to `min_halt_min` (`absorbable = max(0, scheduled_halt - min_halt_min)`).
   - `uncertainty_km` is deterministic per confidence tier, increasing with event age (`event_age_min`) and distance since last anchor, clamped to the current leg.
   - Every position returns a structured `position_basis` (`last_station`, `event_age_min`, `delay_min`, `source`).
4. **Real Curved Corridor Runtime Snapshot:**
   Built from local Geofabrik India OSM data (`india-260701.osm.pbf`) using `compress_station_graph_chain_walk` and `TurnPolicy`, with a precomputed metrics sidecar for instant multi-worker startup.
5. **60fps Radar UX:**
   Compact active-train leg descriptors (`run_id`, `train_number`, `name`, `category`, `livery`, `leg_seq`, `section_id`, `section_ids`, `progress`, `speed_kmh`, `heading_deg`, `confidence_tier`, `uncertainty_km`, `delay_min`, `position_basis`, `leg_coords`, `t0_iso`, `t1_iso`) power 60fps `requestAnimationFrame` interpolation, along-track uncertainty halos, a corridor delay heatmap toggle, a `-12h` to `+4h` Time-Scrub bar, and a `"Why it's here"` Train Inspector.

---

## 2. Target Vertical-Slice Corridors

1. **Dense Trunk Corridor — Delhi–Kanpur–Prayagraj (`NDLS–CNB–PRYJ`)**
   - Mainline trunk (~635 km) including `CSB` (preserving existing fixture compatibility), overlapping Vande Bharat, Rajdhani (multi-day concurrent runs), Superfast Express, and MEMU traffic.
   - Imported with `compression="chain_walk"` and `TurnPolicy(max_deflection_deg=45.0, reversal_stations=frozenset({"CNB", "PRYJ"}))`.
2. **Scenic 3D-Ready Corridor — Katra–Srinagar (`SVDK–SINA`, USBRL & Chenab Bridge)**
   - Mountain alignment across the Chenab Rail Bridge (`corridor_3d_ready=True`), imported from the clipped OSM extract with curved track geometry.

---

## 3. Database Migration: `0002_train_schedules.py`

1. **`train_templates`**: `train_number` (PK, varchar 5), `name`, `category`, `rake_type`, `livery`, `run_days_bitmask` (Mon=bit0 .. Sun=bit6), `origin_code`, `destination_code`, `valid_from`, `valid_to`, `corridor_3d_ready` (bool), `source_dataset_version_id` (FK), `provenance_json`.
2. **`train_template_stops`**: `train_number` (FK), `seq`, `station_code`, `is_halt` (bool), `arr_offset_min` (int nullable), `dep_offset_min` (int nullable), `min_halt_min` (int), `dist_km` (float). PK `(train_number, seq)`.
3. **`train_route_legs`**: `train_number` (FK), `from_seq`, `to_seq`, `section_ids_json` (ordered `section_id` chain), `start_cum_km` (float), `end_cum_km` (float), `geom` (`LineStringWKT`, GIST-indexed on PostgreSQL), `vertex_cum_km_json` (float[] aligned to vertices), `graph_checksum`. PK `(train_number, from_seq, to_seq)`.
4. **`train_run_instances`**: `train_number` (FK), `start_date_ist` (date/str), `status`, `last_station_code`, `last_event_at`, `delay_min`, `confidence_tier`, `uncertainty_km`, `position_basis_json`, `source`, `updated_at`. PK `(train_number, start_date_ist)`. Index `(status, updated_at)`.
5. **`run_events`** (append-only): `id` (PK), `train_number`, `start_date_ist`, `station_code`, `event_type` (`arr`/`dep`/`pass`), `observed_at`, `delay_min`, `source`, `confidence`.
6. **`section_live_state`**: `section_id` (PK), `window_start`, `active_train_count`, `mean_delay_delta_min`, `p90_delay_min`, `congestion_level`, `updated_at`.
7. **Reserved Phase 3+ tables**: `crowd_sightings` (`CHECK (distance_to_track_m <= 1500)`) and `station_board_sweeps`.

---

## 4. Causal As-Of Position & Uncertainty Engine (`app/radar_engine.py`)

```python
position_at(
    template: TrainTemplate,
    stops: list[TrainTemplateStop],
    leg_geoms: dict[tuple[int, int], TrainRouteLeg],
    run_instance: TrainRunInstance,
    run_events: list[RunEvent],
    query_ts_ist: datetime,
) -> TrainPosition | None
```

- **As-Of Event Filtering:** Only `run_events` with `observed_at <= query_ts_ist` are considered. If no event precedes `query_ts_ist`, falls back to `schedule_estimated` (`delay_min = 0`, `last_station = origin`).
- **Dwell Compression:** When `delay_min > 0` at a halt (`is_halt=True`) with scheduled dwell $S = \text{dep\_offset\_min} - \text{arr\_offset\_min}$, projected departure delay is $\max(0,\; \text{delay\_min} - \max(0,\; S - \text{min\_halt\_min}))$.
- **S-Curve Kinematics:** Within a commercial segment between halts $(H_a, H_b)$ of duration $T$, linear progress $u \in [0, 1]$ maps through a smooth trapezoidal accel/cruise/decel profile $p(u)$ (10% accel, 80% cruise, 10% decel), so trains slow into halts and cruise seamlessly past `is_halt=False` waypoints.
- **Uncertainty Bounds:**
  $$\text{uncertainty\_km} = \min\bigl(\text{leg\_km},\; \text{base\_tier\_km} + \text{age\_min} \times k_{\text{tier}} + \text{dist\_since\_anchor\_km} \times d_{\text{tier}}\bigr)$$
  - `crowd_spotted`: base `0.2`, $k=0.04$, $d=0.01$
  - `live_anchored`: base `0.3`, $k=0.05$, $d=0.02$
  - `delay_adjusted`: base `1.0`, $k=0.15$, $d=0.04$
  - `historical_estimated`: base `3.0`, $k=0.25$, $d=0.06$
  - `schedule_estimated`: base `5.0`, $k=0.40$, $d=0.08$

---

## 5. Phase 2 API Contracts

1. `GET /api/radar/active?bbox=minLon,minLat,maxLon,maxLat&t=<iso>` (alias `GET /api/trains/active`) — returns compact active-train leg descriptors (`run_id`, `train_number`, `name`, `category`, `livery`, `leg_seq`, `section_id`, `section_ids`, `progress`, `speed_kmh`, `heading_deg`, `confidence_tier`, `uncertainty_km`, `delay_min`, `position_basis`, `leg_coords`, `t0_iso`, `t1_iso`).
2. `GET /api/trains/{number}/runs` — returns all active/recent `train_run_instances` for `number`.
3. `GET /api/trains/{number}/runs/{start_date}/position?t=<iso>` — returns exact `TrainPosition` + upcoming stop ETAs with dwell compression applied.
4. `GET /api/sections/live-state?bbox=...&t=<iso>` — returns aggregated `section_live_state` (`active_train_count`, `mean_delay_delta_min`, `p90_delay_min`, `congestion_level`) computed directly from active legs' `section_ids`.
