"""Create durable event positions, cursor secrets and scoped retention intervals."""

from __future__ import annotations

import base64
import secrets
from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


class EventStreamMigration:
    """Define the stream schema explicitly and enforce SQLite commit ordering."""

    @staticmethod
    def upgrade() -> None:
        """Seed a stream boundary and keep it transactional with every inserted event."""
        stream = op.create_table(
            "event_stream",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("generation", sa.String(36), nullable=False),
            sa.Column("high_water", sa.Integer(), nullable=False),
            sa.Column("cursor_key", sa.String(44), nullable=False),
            sa.CheckConstraint("id = 1", name="singleton"),
        )
        op.create_table(
            "event_gaps",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("first_id", sa.Integer(), nullable=False),
            sa.Column("last_id", sa.Integer(), nullable=False),
            sa.Column("scope_key", sa.String(64), nullable=False),
            sa.Column("entities", sa.JSON(), nullable=False),
            sa.CheckConstraint("first_id <= last_id", name="ordered_interval"),
        )
        for name in ("first_id", "last_id", "scope_key"):
            op.create_index(f"ix_event_gaps_{name}", "event_gaps", [name])
        op.add_column(
            "runs", sa.Column("record_level", sa.String(10), server_default="debug", nullable=False)
        )
        for name in ("run_id", "operation", "attempt_id"):
            op.create_index(f"ix_events_{name}_id", "events", [name, "id"])
        connection = op.get_bind()
        maximum = int(connection.scalar(sa.text("SELECT COALESCE(MAX(id), 0) FROM events")) or 0)
        if connection.dialect.name == "sqlite":
            maximum = max(
                maximum,
                int(
                    connection.scalar(
                        sa.text("SELECT seq FROM sqlite_sequence WHERE name='events'")
                    )
                    or 0
                ),
            )
        connection.execute(
            stream.insert().values(
                id=1,
                generation=str(uuid4()),
                high_water=maximum,
                cursor_key=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
            )
        )
        if connection.dialect.name == "sqlite":
            connection.exec_driver_sql(
                "CREATE TRIGGER events_committed_position AFTER INSERT ON events "
                + "BEGIN "
                + "SELECT CASE WHEN NEW.id <= (SELECT high_water FROM event_stream WHERE id=1) "
                + "THEN RAISE(ABORT, 'event position cannot be reused') END; "
                + "UPDATE event_stream SET high_water=NEW.id WHERE id=1; "
                + "END"
            )

    @staticmethod
    def downgrade() -> None:
        """Remove event stream metadata without deleting retained diagnostic events."""
        if op.get_bind().dialect.name == "sqlite":
            op.execute("DROP TRIGGER events_committed_position")
        for name in ("run_id", "operation", "attempt_id"):
            op.drop_index(f"ix_events_{name}_id", table_name="events")
        op.drop_column("runs", "record_level")
        op.drop_table("event_gaps")
        op.drop_table("event_stream")


def upgrade() -> None:
    """Apply the event stream revision."""
    EventStreamMigration.upgrade()


def downgrade() -> None:
    """Remove the event stream revision."""
    EventStreamMigration.downgrade()
