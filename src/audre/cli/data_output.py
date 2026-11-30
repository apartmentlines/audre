"""Render compact entity inventories, scope summaries and deletion previews."""

from __future__ import annotations

from collections.abc import Iterator

from audre.domain.contracts import JsonObject
from audre.domain.target_views import TargetInfo
from audre.cli.target_output import TargetOutput


class DataOutput:
    """Share readable scope counts between inspection and confirmation."""

    @staticmethod
    def summary(data: JsonObject) -> Iterator[str]:
        """Show the canonical scope and every kind of object affected by clearing."""
        yield f"Entity: {data['entity']}"
        yield f"Scope: {data.get('target') if data.get('target') is not None else 'all targets'}"
        counts = data.get("counts")
        if isinstance(counts, dict):
            yield ", ".join(f"{value} {name.replace('_', ' ')}" for name, value in counts.items())

    @classmethod
    def lines(cls, data: JsonObject) -> Iterator[str]:
        """Render one result without hiding empty inventories or missing timestamps."""
        entities = data.get("data_entities")
        if isinstance(entities, list):
            if not entities:
                yield "No stored entities."
            for entity in entities:
                if isinstance(entity, dict):
                    yield f"{entity['entity']}: {entity['records']} records"
        summary = data.get("data_summary")
        if isinstance(summary, dict):
            yield from cls.summary(summary)
            targets = summary.get("targets")
            metadata = data.get("target_metadata")
            if isinstance(metadata, list):
                infos = [TargetInfo.model_validate(value) for value in metadata]
                if summary.get("target") is not None and infos:
                    yield from TargetOutput.detail(infos[0])
                else:
                    yield "Targets:"
                    yield from TargetOutput.listing(infos)
            elif isinstance(targets, list):
                yield "Targets:"
                for target in targets:
                    yield f"  {target}"
                if not targets:
                    yield "  None"
            for key in ("first_published_at", "last_retrieved_at", "last_collection_at"):
                yield f"{key.replace('_', ' ').capitalize()}: {summary.get(key) or 'not recorded'}"
        cleared = data.get("cleared_data")
        if isinstance(cleared, dict):
            yield "Collected data cleared:"
            yield from cls.summary(cleared)
