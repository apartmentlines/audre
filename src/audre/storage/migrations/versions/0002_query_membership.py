"""Retain timestamp membership without retaining prior payload versions."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Backfill metadata conservatively, then retain exact future observation state."""
    for name in ("source_posted_at", "first_published_at", "content_changed_at"):
        op.add_column(
            "record_observations", sa.Column(name, sa.DateTime(timezone=True), nullable=True)
        )
    for name in ("first_seen", "content_changed"):
        op.add_column("record_observations", sa.Column(name, sa.Boolean(), nullable=True))
    connection = op.get_bind()
    connection.execute(sa.text("""
        UPDATE record_observations SET
          source_posted_at = (SELECT source_posted_at FROM records WHERE records.id = record_id),
          first_published_at = (SELECT first_published_at FROM records WHERE records.id = record_id),
          content_changed_at = (SELECT content_changed_at FROM records WHERE records.id = record_id),
          first_seen = publication_id = (SELECT first_publication_id FROM records WHERE records.id = record_id),
          content_changed = publication_id = (SELECT last_publication_id FROM records WHERE records.id = record_id)
    """))
    with op.batch_alter_table("record_observations") as batch:
        for name in ("first_published_at", "content_changed_at"):
            batch.alter_column(name, existing_type=sa.DateTime(timezone=True), nullable=False)
        for name in ("first_seen", "content_changed"):
            batch.alter_column(name, existing_type=sa.Boolean(), nullable=False)


def downgrade() -> None:
    """Remove query-membership metadata without changing collected records."""
    with op.batch_alter_table("record_observations") as batch:
        for name in (
            "source_posted_at",
            "first_published_at",
            "content_changed_at",
            "first_seen",
            "content_changed",
        ):
            batch.drop_column(name)
