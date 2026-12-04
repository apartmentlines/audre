"""Read stored and configured entity schemas within an explicitly selected scope."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select

from audre.config.entities import EntityLoader, PayloadValidator
from audre.domain.contracts import JsonObject
from audre.storage.database import Database
from audre.storage.tables import EntitySchemaRow


class SchemaQueries:
    """Share schema observation between authorized remote and trusted local readers."""

    def __init__(self, database: Database, config_dir: Path) -> None:
        self.database: Database = database
        self.entities: EntityLoader = EntityLoader(config_dir)

    def query(
        self, entities: list[str], *, allowed: frozenset[str] | None = None
    ) -> list[JsonObject]:
        """Merge published definitions with configured schemas, filtering before retrieval."""
        names = set(entities) if entities else set(allowed) if allowed is not None else None
        if names is not None and allowed is not None:
            names &= allowed
        definitions: dict[tuple[str, str], JsonObject] = {}
        with self.database.read() as session:
            statement = select(EntitySchemaRow)
            if names is not None:
                statement = statement.where(EntitySchemaRow.entity.in_(names))
            for row in session.scalars(statement):
                definitions[(row.entity, row.version)] = row.definition
        if names is None:
            names = {
                path.stem
                for path in (self.entities.configuration.config_dir / "entities").glob("*.toml")
            }
        for name in sorted(names):
            path = self.entities.configuration.path("entities", name)
            if path.is_file():
                entity = self.entities.load(name)
                definitions.setdefault(
                    (name, entity.schema_version), PayloadValidator(entity).metadata()
                )
        return [definitions[key] for key in sorted(definitions)]
