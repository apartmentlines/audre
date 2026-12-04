"""Resolve pure formatters and isolate failures at the record presentation boundary."""

from __future__ import annotations

import logging

from audre.domain.contracts import PresentationBinding, StoredRecord
from audre.presentation.contracts import PresentedContent, SchemaContext
from audre.presentation.generic import GenericAdapter
from audre.presentation.links import PublicLink
from audre.presentation.registry import PresentationRegistry

logger = logging.getLogger(__name__)


class PresentationService:
    """Share fallback and link validation across every HTTP page."""

    def __init__(self, registry: PresentationRegistry) -> None:
        self.registry: PresentationRegistry = registry

    def present(
        self, record: StoredRecord, schema: SchemaContext, binding: PresentationBinding | None
    ) -> PresentedContent:
        """Resolve configuration first, then isolate only adapter execution failures."""
        name, _ = self.registry.selections(binding, schema.entity)
        adapter = self.registry.adapters.resolve(name)
        try:
            if adapter.supports(schema.model_copy(deep=True)):
                result = adapter.present(record.model_copy(deep=True), schema.model_copy(deep=True))
                result = PresentedContent.model_validate(result.model_dump())
            else:
                result = GenericAdapter().present(record, schema)
                result.notices.append("Generic display for this schema.")
        except Exception:
            logger.warning("Presentation adapter %s failed for record %d", name, record.id)
            result = GenericAdapter().present(record, schema)
            result.notices.append("Generic display; source formatter unavailable for this record.")
        if result.author:
            result.author.url = PublicLink.validate(result.author.url)
        result.attachments = [
            attachment for attachment in result.attachments if PublicLink.validate(attachment.url)
        ]
        return result
