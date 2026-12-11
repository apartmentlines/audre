"""Preserve timestamp precision and enforce parent validity on server databases."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


class PortableRestoreMigration:
    """Keep restored timestamps lossless and parent constraints enforced on MySQL engines."""

    @staticmethod
    def precision(fsp: int) -> None:
        """Apply the selected fractional precision to every stored timestamp."""
        inspector = sa.inspect(op.get_bind())
        for table in inspector.get_table_names():
            for column in inspector.get_columns(table):
                if isinstance(column["type"], sa.DateTime):
                    op.alter_column(
                        table,
                        column["name"],
                        type_=DATETIME(fsp=fsp),
                        existing_type=column["type"],
                        existing_nullable=column["nullable"],
                    )

    @classmethod
    def upgrade(cls) -> None:
        """Use triggers for checks involving auto-generated record identifiers."""
        if op.get_bind().dialect.name not in {"mysql", "mariadb"}:
            return
        cls.precision(6)
        for operation in ("INSERT", "UPDATE"):
            op.execute(
                f"CREATE TRIGGER records_parent_{operation.lower()} AFTER {operation} ON records "
                + "FOR EACH ROW BEGIN IF NEW.parent_id = NEW.id THEN "
                + "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'record cannot parent itself'; "
                + "END IF; END"
            )

    @classmethod
    def downgrade(cls) -> None:
        """Remove the server-specific enforcement and fractional timestamp precision."""
        if op.get_bind().dialect.name not in {"mysql", "mariadb"}:
            return
        for operation in ("insert", "update"):
            op.execute(f"DROP TRIGGER records_parent_{operation}")
        cls.precision(0)


def upgrade() -> None:
    """Apply portable restoration support."""
    PortableRestoreMigration.upgrade()


def downgrade() -> None:
    """Remove portable restoration support."""
    PortableRestoreMigration.downgrade()
