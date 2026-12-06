"""Provide a shared/exclusive coordination row independent of collection writes."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


class MaintenanceMigration:
    """Create the singleton used for server-side collection/cleanup exclusion."""

    @staticmethod
    def upgrade() -> None:
        """Seed the guard without changing retained data."""
        table = op.create_table(
            "maintenance_guard", sa.Column("id", sa.Integer(), primary_key=True)
        )
        op.bulk_insert(table, [{"id": 1}])

    @staticmethod
    def downgrade() -> None:
        """Remove only the coordination row."""
        op.drop_table("maintenance_guard")


def upgrade() -> None:
    """Apply maintenance coordination."""
    MaintenanceMigration.upgrade()


def downgrade() -> None:
    """Remove maintenance coordination."""
    MaintenanceMigration.downgrade()
