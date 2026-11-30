"""Record independent target executions and permanent target publication provenance."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


class TargetExecutionsMigration:
    """Add execution scope without persisting unfinished collection state."""

    @staticmethod
    def upgrade() -> None:
        """Keep publication identities unique to each independently executed target."""
        for table in ("attempts", "publications"):
            op.add_column(table, sa.Column("parent_attempt_id", sa.String(36), nullable=True))
            op.add_column(table, sa.Column("target", sa.Text(), nullable=True))
            op.create_index(f"ix_{table}_parent_attempt_id", table, ["parent_attempt_id"])
        op.add_column(
            "attempts", sa.Column("target_count", sa.Integer(), nullable=False, server_default="0")
        )
        for name in ("inserted", "updated", "unchanged", "skipped"):
            op.add_column(
                "publications", sa.Column(name, sa.Integer(), nullable=False, server_default="0")
            )

    @staticmethod
    def downgrade() -> None:
        """Remove execution grouping without deleting published source records."""
        op.drop_column("attempts", "target_count")
        for name in ("inserted", "updated", "unchanged", "skipped"):
            op.drop_column("publications", name)
        for table in ("publications", "attempts"):
            op.drop_index(f"ix_{table}_parent_attempt_id", table_name=table)
            op.drop_column(table, "target")
            op.drop_column(table, "parent_attempt_id")


def upgrade() -> None:
    """Apply target execution metadata."""
    TargetExecutionsMigration.upgrade()


def downgrade() -> None:
    """Remove target execution metadata."""
    TargetExecutionsMigration.downgrade()
