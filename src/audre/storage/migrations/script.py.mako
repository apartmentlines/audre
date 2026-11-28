"""${message}"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    """Apply this version's explicit schema changes."""
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    """Revert this version's schema changes."""
    ${downgrades if downgrades else "pass"}
