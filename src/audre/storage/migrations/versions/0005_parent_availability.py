"""Retain explicit unavailable ancestor references without manufacturing parent records."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable relationship evidence without changing existing record identities."""
    op.add_column("records", sa.Column("source_root_identity", sa.Text(), nullable=True))
    op.add_column("records", sa.Column("parent_unavailable_reason", sa.String(24), nullable=True))
    op.add_column(
        "records", sa.Column("parent_verified_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    """Remove availability metadata while preserving records and their established links."""
    op.drop_column("records", "parent_verified_at")
    op.drop_column("records", "parent_unavailable_reason")
    op.drop_column("records", "source_root_identity")
