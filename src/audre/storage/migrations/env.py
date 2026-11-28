"""Run migrations using an explicitly supplied, application-owned connection."""

from __future__ import annotations

from alembic import context

from audre.storage.tables import Base


class MigrationEnvironment:
    """Keep migration connection ownership in the invoking Database service."""

    def run(self) -> None:
        """Apply a migration transaction on the supplied connection."""
        connection = context.config.attributes.get("connection")
        if connection is None:
            raise RuntimeError("Migrations require an application-owned connection")
        context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


MigrationEnvironment().run()
