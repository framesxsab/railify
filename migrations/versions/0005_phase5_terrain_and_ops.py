"""Add Phase 5 sweeper_leases table for multi-worker background sweep coordination.

Revision ID: 0005_phase5_terrain_and_ops
Revises: 0004_phase4_national_scale
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_phase5_terrain_and_ops"
down_revision: str | Sequence[str] | None = "0004_phase4_national_scale"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sweeper_leases",
        sa.Column("lease_key", sa.String(length=64), nullable=False),
        sa.Column("holder_id", sa.String(length=128), nullable=False),
        sa.Column("acquired_at", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("lease_key"),
    )


def downgrade() -> None:
    op.drop_table("sweeper_leases")
