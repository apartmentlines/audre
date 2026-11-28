"""Retain successful configured-to-observed target resolution with publication provenance."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create generic entity-scoped aliases atomically maintained by the publisher."""
    op.create_table(
        "target_resolutions",
        sa.Column("entity", sa.String(100), sa.ForeignKey("entities.name"), primary_key=True),
        sa.Column("requested_digest", sa.String(64), primary_key=True),
        sa.Column("requested", sa.Text(), nullable=False),
        sa.Column("resolved", sa.Text(), nullable=False),
        sa.Column("publication_id", sa.Integer(), sa.ForeignKey("publications.id"), nullable=False),
    )


def downgrade() -> None:
    """Remove aliases without deleting source records or their provenance."""
    op.drop_table("target_resolutions")
