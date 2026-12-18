"""Add Phase 4 national metrics, build reports, spatial indexes, and schedule provenance.

Revision ID: 0004_phase4_national_scale
Revises: 0003_phase3_sweeps_and_sightings
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_phase4_national_scale"
down_revision: str | Sequence[str] | None = "0003_phase3_sweeps_and_sightings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_stations_lat_lon", "stations", ["latitude", "longitude"])

    with op.batch_alter_table("train_templates") as batch_op:
        batch_op.add_column(
            sa.Column(
                "data_provenance",
                sa.String(length=32),
                nullable=False,
                server_default="real_timetable",
            )
        )

    op.create_table(
        "national_station_metrics",
        sa.Column("dataset_version_id", sa.String(length=96), nullable=False),
        sa.Column("station_code", sa.String(length=8), nullable=False),
        sa.Column("in_degree", sa.Integer(), nullable=False),
        sa.Column("out_degree", sa.Integer(), nullable=False),
        sa.Column("degree_centrality", sa.Float(), nullable=False),
        sa.Column("betweenness_centrality", sa.Float(), nullable=True),
        sa.Column("corridor_importance", sa.Float(), nullable=True),
        sa.Column("component_id", sa.Integer(), nullable=False),
        sa.Column("component_size", sa.Integer(), nullable=False),
        sa.Column(
            "is_broad_gauge_backbone",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.ForeignKeyConstraint(
            ["dataset_version_id"],
            ["dataset_versions.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("dataset_version_id", "station_code"),
    )
    op.create_index(
        "ix_national_station_metrics_component",
        "national_station_metrics",
        ["component_id", "corridor_importance"],
    )

    op.create_table(
        "national_build_reports",
        sa.Column("dataset_version_id", sa.String(length=96), nullable=False),
        sa.Column("total_stations", sa.Integer(), nullable=False),
        sa.Column("snapped_stations", sa.Integer(), nullable=False),
        sa.Column("orphan_stations", sa.Integer(), nullable=False),
        sa.Column("total_sections", sa.Integer(), nullable=False),
        sa.Column("largest_component_stations", sa.Integer(), nullable=False),
        sa.Column("largest_broad_gauge_stations", sa.Integer(), nullable=False),
        sa.Column("largest_broad_gauge_coverage_pct", sa.Float(), nullable=False),
        sa.Column("heritage_island_components", sa.Integer(), nullable=False),
        sa.Column("topology_gate_passed", sa.Boolean(), nullable=False),
        sa.Column("report_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_version_id"],
            ["dataset_versions.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("dataset_version_id"),
    )


def downgrade() -> None:
    op.drop_table("national_build_reports")
    op.drop_index(
        "ix_national_station_metrics_component",
        table_name="national_station_metrics",
    )
    op.drop_table("national_station_metrics")

    with op.batch_alter_table("train_templates") as batch_op:
        batch_op.drop_column("data_provenance")

    op.drop_index("ix_stations_lat_lon", table_name="stations")
