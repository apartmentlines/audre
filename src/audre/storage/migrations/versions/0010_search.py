"""Track rebuildable search state and deletion recovery independently of source rows."""

from __future__ import annotations

from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


class SearchMigration:
    """Assign each database a durable search namespace without contacting the service."""

    @staticmethod
    def upgrade() -> None:
        """Create identity, unfinished-task tracking and durable per-record desired state."""
        table = op.create_table(
            "search_index",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("uid", sa.String(64), nullable=False, unique=True),
            sa.Column("endpoint", sa.Text(), nullable=True),
            sa.Column("task_id", sa.Integer(), nullable=True),
            sa.Column("task_stamp", sa.String(100), nullable=True),
            sa.Column("action", sa.String(20), nullable=True),
            sa.Column("submitted", sa.JSON(), nullable=False),
        )
        op.bulk_insert(table, [{"id": 1, "uid": f"audre_{uuid4().hex}", "submitted": {}}])
        op.create_table(
            "search_records",
            sa.Column("record_id", sa.Integer(), primary_key=True),
            sa.Column("entity", sa.String(100), nullable=False),
            sa.Column("desired", sa.String(64), nullable=True),
            sa.Column("confirmed", sa.String(64), nullable=True),
            sa.Column("projection_version", sa.Integer(), nullable=False),
            sa.Column("failure", sa.String(200), nullable=True),
        )
        op.create_index("ix_search_records_entity", "search_records", ["entity"])

    @staticmethod
    def downgrade() -> None:
        """Remove local bookkeeping without affecting authoritative content or remote indexes."""
        op.drop_table("search_records")
        op.drop_table("search_index")


def upgrade() -> None:
    """Apply search bookkeeping."""
    SearchMigration.upgrade()


def downgrade() -> None:
    """Remove search bookkeeping."""
    SearchMigration.downgrade()
