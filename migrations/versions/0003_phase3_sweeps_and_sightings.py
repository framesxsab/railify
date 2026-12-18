"""Evolve run_events, station_board_sweeps, and crowd_sightings for Phase 3.

Revision ID: 0003_phase3_sweeps_and_sightings
Revises: 0002_train_schedules
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_phase3_sweeps_and_sightings"
down_revision: str | Sequence[str] | None = "0002_train_schedules"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("run_events") as batch_op:
        batch_op.add_column(sa.Column("observed_bucket", sa.String(length=32), nullable=True))
        batch_op.create_unique_constraint(
            "uq_run_events_idempotency",
            [
                "train_number",
                "start_date_ist",
                "station_code",
                "event_type",
                "source",
                "observed_bucket",
            ],
        )

    with op.batch_alter_table("station_board_sweeps") as batch_op:
        batch_op.add_column(
            sa.Column(
                "provider",
                sa.String(length=64),
                nullable=False,
                server_default="replay",
            )
        )
        batch_op.add_column(
            sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0.0")
        )
        batch_op.add_column(
            sa.Column("trains_updated", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("status", sa.String(length=24), nullable=False, server_default="ok")
        )
        batch_op.add_column(sa.Column("error_code", sa.String(length=64), nullable=True))

    with op.batch_alter_table("crowd_sightings") as batch_op:
        batch_op.add_column(sa.Column("along_track_km", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("client_ip_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("quarantine_reason", sa.String(length=64), nullable=True))
        batch_op.create_index(
            "ix_crowd_sightings_run_observed",
            ["train_number", "start_date_ist", "observed_at"],
        )


def downgrade() -> None:
    with op.batch_alter_table("crowd_sightings") as batch_op:
        batch_op.drop_index("ix_crowd_sightings_run_observed")
        batch_op.drop_column("quarantine_reason")
        batch_op.drop_column("client_ip_hash")
        batch_op.drop_column("along_track_km")

    with op.batch_alter_table("station_board_sweeps") as batch_op:
        batch_op.drop_column("error_code")
        batch_op.drop_column("status")
        batch_op.drop_column("trains_updated")
        batch_op.drop_column("latency_ms")
        batch_op.drop_column("provider")

    with op.batch_alter_table("run_events") as batch_op:
        batch_op.drop_constraint("uq_run_events_idempotency", type_="unique")
        batch_op.drop_column("observed_bucket")
