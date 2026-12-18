"""Create Phase 2 schedule, leg-geometry, run-instance, and live section tables.

Revision ID: 0002_train_schedules
Revises: 0001_canonical_network
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.persistence import LineStringWKT

revision: str = "0002_train_schedules"
down_revision: str | Sequence[str] | None = "0001_canonical_network"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "train_templates",
        sa.Column("train_number", sa.String(length=5), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("rake_type", sa.String(length=32), nullable=False),
        sa.Column("livery", sa.String(length=32), nullable=False),
        sa.Column("run_days_bitmask", sa.SmallInteger(), nullable=False),
        sa.Column("origin_code", sa.String(length=8), nullable=False),
        sa.Column("destination_code", sa.String(length=8), nullable=False),
        sa.Column("corridor_3d_ready", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("valid_from", sa.String(length=10), nullable=False),
        sa.Column("valid_to", sa.String(length=10), nullable=True),
        sa.Column("source_dataset_version_id", sa.String(length=96), nullable=False),
        sa.Column("provenance_json", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["source_dataset_version_id"],
            ["dataset_versions.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("train_number"),
    )

    op.create_table(
        "train_template_stops",
        sa.Column("train_number", sa.String(length=5), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("station_code", sa.String(length=8), nullable=False),
        sa.Column("is_halt", sa.Boolean(), nullable=False),
        sa.Column("arr_offset_min", sa.Integer(), nullable=True),
        sa.Column("dep_offset_min", sa.Integer(), nullable=True),
        sa.Column("min_halt_min", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("dist_km", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["train_number"],
            ["train_templates.train_number"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("train_number", "seq"),
    )

    op.create_table(
        "train_route_legs",
        sa.Column("train_number", sa.String(length=5), nullable=False),
        sa.Column("from_seq", sa.Integer(), nullable=False),
        sa.Column("to_seq", sa.Integer(), nullable=False),
        sa.Column("from_code", sa.String(length=8), nullable=False),
        sa.Column("to_code", sa.String(length=8), nullable=False),
        sa.Column("section_ids_json", sa.Text(), nullable=False),
        sa.Column("start_cum_km", sa.Float(), nullable=False),
        sa.Column("end_cum_km", sa.Float(), nullable=False),
        sa.Column("geom", LineStringWKT(), nullable=False),
        sa.Column("vertex_cum_km_json", sa.Text(), nullable=False),
        sa.Column("graph_checksum", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["train_number"],
            ["train_templates.train_number"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("train_number", "from_seq", "to_seq"),
    )
    if bind.dialect.name == "postgresql":
        op.create_index(
            "ix_train_route_legs_geom_gist",
            "train_route_legs",
            ["geom"],
            postgresql_using="gist",
        )

    op.create_table(
        "train_run_instances",
        sa.Column("train_number", sa.String(length=5), nullable=False),
        sa.Column("start_date_ist", sa.String(length=10), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("last_station_code", sa.String(length=8), nullable=True),
        sa.Column("last_event_at", sa.String(length=64), nullable=True),
        sa.Column("delay_min", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("confidence_tier", sa.String(length=32), nullable=False),
        sa.Column("uncertainty_km", sa.Float(), nullable=False),
        sa.Column("position_basis_json", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["train_number"],
            ["train_templates.train_number"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("train_number", "start_date_ist"),
    )
    op.create_index(
        "ix_train_run_instances_status_updated",
        "train_run_instances",
        ["status", "updated_at"],
    )

    op.create_table(
        "run_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("train_number", sa.String(length=5), nullable=False),
        sa.Column("start_date_ist", sa.String(length=10), nullable=False),
        sa.Column("station_code", sa.String(length=8), nullable=False),
        sa.Column("event_type", sa.String(length=16), nullable=False),
        sa.Column("observed_at", sa.String(length=64), nullable=False),
        sa.Column("delay_min", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("confidence", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["train_number", "start_date_ist"],
            ["train_run_instances.train_number", "train_run_instances.start_date_ist"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "section_live_state",
        sa.Column("section_id", sa.String(length=64), nullable=False),
        sa.Column("window_start", sa.String(length=64), nullable=False),
        sa.Column("active_train_count", sa.Integer(), nullable=False),
        sa.Column("mean_delay_delta_min", sa.Float(), nullable=False),
        sa.Column("p90_delay_min", sa.Float(), nullable=False),
        sa.Column("congestion_level", sa.String(length=16), nullable=False),
        sa.Column("updated_at", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("section_id"),
    )

    op.create_table(
        "crowd_sightings",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("train_number", sa.String(length=5), nullable=False),
        sa.Column("start_date_ist", sa.String(length=10), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("distance_to_track_m", sa.Float(), nullable=False),
        sa.Column("observed_at", sa.String(length=64), nullable=False),
        sa.Column("device_hash", sa.String(length=64), nullable=False),
        sa.Column("accepted", sa.Boolean(), nullable=False),
        sa.CheckConstraint("distance_to_track_m <= 1500", name="ck_sighting_geofence"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "station_board_sweeps",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("station_code", sa.String(length=8), nullable=False),
        sa.Column("swept_at", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("trains_captured_count", sa.Integer(), nullable=False),
        sa.Column("payload_checksum", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("station_board_sweeps")
    op.drop_table("crowd_sightings")
    op.drop_table("section_live_state")
    op.drop_table("run_events")
    op.drop_table("train_run_instances")
    op.drop_table("train_route_legs")
    op.drop_table("train_template_stops")
    op.drop_table("train_templates")
