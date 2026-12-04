"""Demonstrate independent pure formatting and analytics for synthetic LinkedIn-like data.

This is an executable extension reference, not a LinkedIn collector or a claim
about a live source schema. Run ``pytest -q tests/test_web_extensions.py`` to
exercise its ordinary local routes, registration and configuration inheritance.
"""

from __future__ import annotations

from typing import override

from collections.abc import Sequence

from audre.analytics.contracts import (
    AggregationContext,
    AnalyticsRecord,
    MetricAccumulator,
    MetricDefinition,
    MetricResult,
)
from audre.domain.contracts import StoredRecord
from audre.presentation.contracts import Author, PresentedContent, RecordKind, SchemaContext
from audre.presentation.registry import PresentationRegistry


class LinkedInLikeSchema:
    """Recognize the example's immutable version and differently named observed fields."""

    @staticmethod
    def supports(schema: SchemaContext) -> bool:
        """Check structure as well as entity-local version numbers."""
        properties = schema.payload_schema.get("properties")
        return (
            schema.schema_version == "1"
            and schema.payload_schema.get("type") == "object"
            and isinstance(properties, dict)
            and properties.get("message") == {"type": ["string", "null"]}
            and properties.get("category") == {"enum": ["update", "comment", "reply"]}
            and properties.get("impressions") == {"type": ["integer", "null"], "minimum": 0}
        )

    @staticmethod
    def kind(record: StoredRecord) -> RecordKind:
        """Interpret only the explicitly defined example categories."""
        category = record.payload.get("category")
        if category == "update":
            return "post"
        if category == "comment":
            return "comment"
        return "reply" if category == "reply" else "record"


class LinkedInExampleAdapter:
    """Map collected example text and creator names into shared, escaped cards."""

    name: str = "linkedin_example"

    def supports(self, schema: SchemaContext) -> bool:
        """Use the stored schema, not the current entity's replacement definition."""
        return LinkedInLikeSchema.supports(schema)

    def present(self, record: StoredRecord, schema: SchemaContext) -> PresentedContent:
        """Return structured values without fetching, changing or interpreting shared metadata."""
        del schema
        message, creator = record.payload.get("message"), record.payload.get("creator")
        return PresentedContent(
            kind=LinkedInLikeSchema.kind(record),
            body=message if isinstance(message, str) else None,
            author=Author(name=creator) if isinstance(creator, str) else None,
        )


class CompactLinkedInAdapter(LinkedInExampleAdapter):
    """Demonstrate an entity-level display override with no metric implementation."""

    name: str = "linkedin_compact"

    @override
    def present(self, record: StoredRecord, schema: SchemaContext) -> PresentedContent:
        """Keep the main card compact while the shared raw disclosure retains every field."""
        content = super().present(record, schema)
        content.author = None
        content.notices.append("Compact example formatter.")
        return content


class ImpressionTotal:
    """Accumulate latest observed values with constant numeric state and explicit eligibility."""

    def __init__(self) -> None:
        self.total: int = 0
        self.eligible: int = 0

    def add(self, records: Sequence[AnalyticsRecord]) -> None:
        """Count an observed zero, excluding absent/null values and booleans."""
        for item in records:
            value = item.record.payload.get("impressions")
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                self.total += value
                self.eligible += 1

    def finish(self) -> Sequence[MetricResult]:
        """An empty eligible set is unavailable; it is not an observed zero."""
        return [
            MetricResult(
                name="observed_impressions",
                value=self.total if self.eligible else None,
                eligible_records=self.eligible,
            )
        ]


class LinkedInExampleMetrics:
    """Declare independent classification and a source-specific current-value measure."""

    name: str = "linkedin_metrics"
    metrics: list[MetricDefinition] = [
        MetricDefinition(
            name="observed_impressions",
            label="Latest observed impressions",
            unit="impressions",
            missing_policy="exclude",
            description="Sum explicitly stored current impression values for selected records. This is not an impression history, rate or engagement score.",
        )
    ]

    def supports(self, schema: SchemaContext) -> bool:
        """Use the same explicit schema meaning without invoking a formatter."""
        return LinkedInLikeSchema.supports(schema)

    def classify(self, record: StoredRecord, schema: SchemaContext) -> RecordKind:
        """Classify detached source values independently of which display adapter is selected."""
        del schema
        return LinkedInLikeSchema.kind(record)

    def accumulator(self, context: AggregationContext) -> MetricAccumulator:
        """Return fresh numeric state without retaining source payloads or opening resources."""
        del context
        return ImpressionTotal()


class ExampleWebExtensions:
    """Compose names explicitly; TOML never loads Python and registration starts no collection."""

    @staticmethod
    def registry() -> PresentationRegistry:
        """Add example capabilities to the ordinary built-ins for injection into create_app."""
        registry = PresentationRegistry.builtins()
        registry.adapters.register("linkedin_example", LinkedInExampleAdapter())
        registry.adapters.register("linkedin_compact", CompactLinkedInAdapter())
        registry.analytics.register("linkedin_metrics", LinkedInExampleMetrics())
        registry.register_site("linkedin", "linkedin_example", "linkedin_metrics")
        return registry
