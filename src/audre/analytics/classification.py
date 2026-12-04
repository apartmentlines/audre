"""Select classification independently and expose failures without partial totals."""

from __future__ import annotations

import logging

from audre.domain.contracts import Contract, PresentationBinding, StoredRecord
from audre.presentation.contracts import RecordKind, SchemaContext
from audre.presentation.registry import PresentationRegistry

logger = logging.getLogger(__name__)


class Classification(Contract):
    """Distinguish unsupported values from failed provider-derived results."""

    kind: RecordKind = "record"
    unavailable: bool = False
    notice: str | None = None


class ClassificationService:
    """Use only registered providers, never display adapters, for header counts."""

    def __init__(self, registry: PresentationRegistry) -> None:
        self.registry: PresentationRegistry = registry

    def classify(
        self, record: StoredRecord, schema: SchemaContext, binding: PresentationBinding | None
    ) -> Classification:
        """Preserve generic counts and signal callers to omit failed derived totals."""
        _, name = self.registry.selections(binding, schema.entity)
        if name is None:
            return Classification()
        provider = self.registry.analytics.resolve(name)
        try:
            if not provider.supports(schema.model_copy(deep=True)):
                return Classification(notice="Unclassified schema.")
            return Classification(
                kind=provider.classify(record.model_copy(deep=True), schema.model_copy(deep=True))
            )
        except Exception:
            logger.warning(
                "Analytics provider %r failed for entity %r record %d schema %r",
                name,
                record.entity,
                record.id,
                record.schema_version[:200],
            )
            return Classification(unavailable=True, notice="Source classification unavailable.")
