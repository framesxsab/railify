"""Create the canonical PostGIS network store.

Revision ID: 0001_canonical_network
Revises:
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.persistence import LineStringWKT, PointWKT

revision: str = "0001_canonical_network"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS postgis")

    op.create_table(
        "datasets",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "import_runs",
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("dataset_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("issues_json", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("content_hash"),
    )
    op.create_table(
        "dataset_versions",
        sa.Column("id", sa.String(length=96), nullable=False),
        sa.Column("dataset_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("classification", sa.String(length=32), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("source_name", sa.String(length=255), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("license", sa.String(length=128), nullable=False),
        sa.Column("retrieved_at", sa.String(length=64), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("content_hash"),
        sa.UniqueConstraint(
            "dataset_id",
            "version",
            name="uq_dataset_versions_identity",
        ),
    )
    op.create_table(
        "stations",
        sa.Column("dataset_version_id", sa.String(length=96), nullable=False),
        sa.Column("code", sa.String(length=8), nullable=False),
        sa.Column("station_id", sa.String(length=32), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("state_code", sa.String(length=3), nullable=False),
        sa.Column("state_name", sa.String(length=255), nullable=False),
        sa.Column("zone_code", sa.String(length=6), nullable=False),
        sa.Column("zone_name", sa.String(length=255), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("location", PointWKT(), nullable=False),
        sa.Column("source_name", sa.String(length=255), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("license", sa.String(length=128), nullable=False),
        sa.Column("retrieved_at", sa.String(length=64), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_version_id"],
            ["dataset_versions.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("dataset_version_id", "code"),
    )
    op.create_table(
        "sections",
        sa.Column("dataset_version_id", sa.String(length=96), nullable=False),
        sa.Column("section_id", sa.String(length=40), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("from_code", sa.String(length=8), nullable=False),
        sa.Column("to_code", sa.String(length=8), nullable=False),
        sa.Column("gauge", sa.String(length=16), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("distance_km", sa.Float(), nullable=False),
        sa.Column("geometry", LineStringWKT(), nullable=False),
        sa.Column("coordinates_json", sa.Text(), nullable=False),
        sa.Column("source_name", sa.String(length=255), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("license", sa.String(length=128), nullable=False),
        sa.Column("retrieved_at", sa.String(length=64), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_version_id"],
            ["dataset_versions.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_version_id", "from_code"],
            ["stations.dataset_version_id", "stations.code"],
            name="fk_sections_from_station",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_version_id", "to_code"],
            ["stations.dataset_version_id", "stations.code"],
            name="fk_sections_to_station",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("dataset_version_id", "section_id"),
    )
    if bind.dialect.name == "postgresql":
        op.create_index(
            "ix_stations_location_gist",
            "stations",
            ["location"],
            postgresql_using="gist",
        )
        op.create_index(
            "ix_sections_geometry_gist",
            "sections",
            ["geometry"],
            postgresql_using="gist",
        )


def downgrade() -> None:
    op.drop_table("sections")
    op.drop_table("stations")
    op.drop_table("dataset_versions")
    op.drop_table("import_runs")
    op.drop_table("datasets")
