"""Persist immutable entity definitions without tying them to a website schema."""

from __future__ import annotations

import hashlib
import json

from sqlalchemy.orm import Session

from audre.config.entities import PayloadValidator
from audre.domain.contracts import Entity
from audre.domain.errors import ConfigurationError
from audre.storage.tables import EntityRow, EntitySchemaRow


class EntityCatalog:
    """Register namespaces and preserve the meaning of each published schema version."""

    def ensure_namespace(self, session: Session, name: str) -> None:
        """Create a namespace within the caller's transaction before any records exist."""
        if session.get(EntityRow, name) is None:
            session.add(EntityRow(name=name))
            session.flush()

    def ensure_schema(self, session: Session, entity: Entity) -> EntitySchemaRow:
        """Insert or compare an immutable schema snapshot in the publication transaction.

        :raises ConfigurationError: If a published schema version changed meaning.
        """
        definition = PayloadValidator(entity).metadata()
        digest = hashlib.sha256(
            json.dumps(definition, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
        ).hexdigest()
        self.ensure_namespace(session, entity.name)
        existing = session.get(EntitySchemaRow, (entity.name, entity.schema_version))
        if existing is not None:
            if existing.definition_digest != digest or existing.definition != definition:
                raise ConfigurationError(
                    f"Entity {entity.name}: schema version {entity.schema_version} changed; "
                    + "use a new schema_version"
                )
            return existing
        snapshot = EntitySchemaRow(
            entity=entity.name,
            version=entity.schema_version,
            definition=definition,
            definition_digest=digest,
        )
        session.add(snapshot)
        session.flush()
        return snapshot
