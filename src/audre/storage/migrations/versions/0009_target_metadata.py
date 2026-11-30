"""Store descriptive target metadata and dated membership observations."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


class TargetMetadataMigration:
    """Create reporting tables without inventing observations for existing records."""

    @staticmethod
    def upgrade() -> None:
        """Create canonical target identity and publication-scoped measurements."""
        op.create_table(
            "targets",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("entity", sa.String(100), sa.ForeignKey("entities.name"), nullable=False),
            sa.Column("site", sa.String(100), nullable=False),
            sa.Column("target_digest", sa.String(64), nullable=False),
            sa.Column("canonical_target", sa.Text(), nullable=False),
            sa.Column("name", sa.Text(), nullable=True),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("source_created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("first_observed_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "publication_id", sa.Integer(), sa.ForeignKey("publications.id"), nullable=False
            ),
            sa.UniqueConstraint("entity", "site", "target_digest", name="uq_targets_scope"),
        )
        op.create_table(
            "target_metrics",
            sa.Column("target_id", sa.Integer(), sa.ForeignKey("targets.id"), primary_key=True),
            sa.Column(
                "publication_id", sa.Integer(), sa.ForeignKey("publications.id"), primary_key=True
            ),
            sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("member_count", sa.Integer(), nullable=True),
            sa.CheckConstraint(
                "member_count IS NULL OR member_count >= 0", name="nonnegative_members"
            ),
        )
        op.create_index(
            "ix_target_metrics_observed", "target_metrics", ["target_id", "observed_at"]
        )

    @staticmethod
    def downgrade() -> None:
        """Remove target observations while retaining discussion data."""
        op.drop_table("target_metrics")
        op.drop_table("targets")


def upgrade() -> None:
    """Apply the target metadata tables."""
    TargetMetadataMigration.upgrade()


def downgrade() -> None:
    """Remove the target metadata tables."""
    TargetMetadataMigration.downgrade()
