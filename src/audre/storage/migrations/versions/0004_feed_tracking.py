"""Persist verified feed coverage in the same transaction as collected records."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create empty tracking without inferring coverage from existing record timestamps."""
    op.create_table(
        "feed_tracking",
        sa.Column("entity", sa.String(100), sa.ForeignKey("entities.name"), primary_key=True),
        sa.Column("site", sa.String(100), primary_key=True),
        sa.Column("target_digest", sa.String(64), primary_key=True),
        sa.Column("feed", sa.String(20), primary_key=True),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column("newest_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_completed_run", sa.DateTime(timezone=True), nullable=False),
        sa.Column("publication_id", sa.Integer(), sa.ForeignKey("publications.id"), nullable=False),
        sa.CheckConstraint(
            "newest_timestamp IS NULL OR newest_timestamp <= last_completed_run",
            name="timestamp_within_run",
        ),
    )


def downgrade() -> None:
    """Remove source coverage tracking without deleting published discussion history."""
    op.drop_table("feed_tracking")
