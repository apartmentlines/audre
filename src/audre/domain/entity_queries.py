"""Define bounded entity discovery and optional collection inspection."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from audre.domain.collection_views import CollectionSummary
from audre.domain.contracts import Contract, Name


class EntityQuery(Contract):
    """List permitted namespaces or inspect an exact entity without exposing configuration."""

    entity: Name | None = Field(default=None, description="Exact entity name; omit for inventory.")
    include_summary: bool = Field(
        default=False, description="Include stored counts and collection freshness for each result."
    )
    page_size: int = Field(default=50, ge=1, le=200)
    max_response_bytes: int = Field(default=4_000_000, ge=1024, le=32_000_000)
    cursor: str | None = Field(
        default=None, description="Previous next_cursor with unchanged selection; omit to restart."
    )

    @model_validator(mode="after")
    def selection(self) -> Self:
        """Reject inventory positions on an exact lookup."""
        if self.entity is not None and self.cursor is not None:
            raise ValueError("entity cannot be combined with cursor")
        return self


class EntityInfo(Contract):
    """Give clients an identity for targets, schemas, records and analytics."""

    entity: Name
    display_name: str
    configured: bool
    stored: bool
    records: int = Field(
        ge=0, description="Current stored record count; zero includes empty entities."
    )
    collection: CollectionSummary | None = Field(
        default=None, description="Present only when include_summary=true."
    )


class EntityResult(Contract):
    """Page names in lexical order with current counts and optional summaries."""

    entities: list[EntityInfo]
    next_cursor: str | None = Field(
        description="Pass as cursor with unchanged selection; null completes inventory or exact lookup."
    )
    consistency: Literal["current_values"] = Field(
        default="current_values",
        description="Each page reflects current inventory and collection counts. Concurrent configuration or publication may change results.",
    )
