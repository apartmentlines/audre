"""Assemble bounded, escaped-by-template record cards without database access."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from flask import url_for

from audre.domain.browse import BrowseRecord, BrowseRequest
from audre.domain.contracts import PresentationBinding
from audre.presentation.contracts import DisplayField, PresentedContent, SchemaContext
from audre.presentation.generic import ContentPreview
from audre.presentation.links import PublicLink
from audre.presentation.service import PresentationService
from audre.web.parameters import WebParameters


@dataclass(frozen=True)
class RecordCard:
    """Bound every visible text section while keeping complete-record navigation explicit."""

    id: int
    content: PresentedContent
    source_url: str | None
    source_time: str
    metadata: list[tuple[str, str]]
    fields: list[DisplayField]
    raw: str
    raw_truncated: bool
    body_truncated: bool
    detail_url: str
    thread_url: str
    parent_url: str | None
    is_match: bool
    depth: int
    group_id: int
    boundary: str | None
    focused: bool
    target_label: str
    target_url: str


@dataclass(frozen=True)
class RecordBlock:
    """Represent iterative tree markup without recursively rendering arbitrary-depth content."""

    kind: Literal["card", "open", "close"]
    card: RecordCard | None = None
    parent_id: int | None = None


class CardLayout:
    """Group complete on-page descendants in native disclosures, with bounded DOM nesting."""

    @staticmethod
    def blocks(cards: list[RecordCard], nested: bool) -> list[RecordBlock]:
        """Keep flat feeds flat and cap disclosure nesting at the visual six-level limit."""
        result: list[RecordBlock] = []
        level = 0
        previous: RecordCard | None = None
        for card in cards:
            depth = min(card.depth, 6) if nested else 0
            while level > depth:
                result.append(RecordBlock("close"))
                level -= 1
            while level < depth:
                result.append(RecordBlock("open", parent_id=previous.id if previous else None))
                level += 1
            result.append(RecordBlock("card", card=card))
            previous = card
        result.extend(RecordBlock("close") for _ in range(level))
        return result


class CardBuilder:
    """Share formatting, text bounds, safe URLs and permalink behavior across views."""

    def __init__(self, presentation: PresentationService) -> None:
        self.presentation: PresentationService = presentation

    @staticmethod
    def time(value: datetime | None) -> str:
        """Label absolute UTC times consistently; unknown source dates remain unknown."""
        return value.strftime("%Y-%m-%d %H:%M:%S UTC") if value else "Unknown"

    @staticmethod
    def link(value: str | None) -> str | None:
        """Validate links and omit unreasonable attribute-sized values from list cards."""
        return PublicLink.validate(value) if value is not None and len(value) <= 2048 else None

    def build(
        self,
        item: BrowseRecord,
        schema: SchemaContext,
        binding: PresentationBinding | None,
        origin: BrowseRequest,
        focus: int | None = None,
        target_name: str | None = None,
    ) -> RecordCard:
        """Create detached display values; raw JSON and relationships remain common."""
        record = item.record
        content = self.presentation.present(record, schema, binding)
        body_truncated = content.body is not None and len(content.body) > 4000
        if content.body is not None:
            content.body = ContentPreview.text(content.body)
        if content.title is not None:
            content.title = ContentPreview.text(content.title, 240)
        if content.author:
            if content.author.name is not None:
                content.author.name = ContentPreview.text(content.author.name, 200)
            content.author.url = self.link(content.author.url)
        content.notices = [ContentPreview.text(value, 300) for value in content.notices[:8]]
        content.attachments = [value for value in content.attachments[:10] if self.link(value.url)]
        for value in content.attachments:
            value.label = ContentPreview.text(value.label, 200)
        for metric in content.metrics[:20]:
            metric.label, metric.unit = ContentPreview.text(metric.label, 200), ContentPreview.text(
                metric.unit, 40
            )
        content.metrics = content.metrics[:20]
        extra = content.extra_fields[:40]
        fields = ContentPreview.fields(
            {field.name: field.value for field in extra},
            {field.name: field.label for field in extra},
        )
        fields_truncated = {field.name for field in extra if field.truncated}
        raw = ContentPreview.json(record.model_dump(mode="json"))
        thread_url = (
            WebParameters.link("thread", origin, record_id=record.id, changes={"focus": record.id})
            + f"#record-{record.id}"
        )
        parent_url = None
        if record.parent_id is not None:
            parent_url = (
                WebParameters.link(
                    "thread", origin, record_id=record.id, changes={"focus": record.parent_id}
                )
                + f"#record-{record.parent_id}"
            )
        return RecordCard(
            id=record.id,
            content=content,
            source_url=self.link(record.source_url),
            source_time=(
                self.time(record.source_posted_at)
                if record.source_posted_at
                else "Source time unknown"
            ),
            metadata=[
                ("Record", str(record.id)),
                ("Target", ContentPreview.text(record.target, 300)),
                ("Schema version", ContentPreview.text(record.schema_version, 100)),
                ("Retrieved", self.time(record.retrieved_at)),
                ("First published", self.time(record.first_published_at)),
                ("Content changed", self.time(record.content_changed_at)),
                ("Parent status", record.parent_status),
                (
                    "Parent availability reason",
                    record.parent_unavailable_reason or "Not applicable",
                ),
                ("Parent verified", self.time(record.parent_verified_at)),
                ("Source identity", ContentPreview.text(record.source_identity, 300)),
                (
                    "Source parent identity",
                    ContentPreview.text(record.source_parent_identity or "None", 300),
                ),
                (
                    "Source root identity",
                    ContentPreview.text(record.source_root_identity or "None", 300),
                ),
                ("Profile / plan", f"{record.profile} / {record.plan}"),
                ("Run / attempt", f"{record.run_id.value} / {record.attempt_id.value}"),
            ],
            fields=[
                field.model_copy(
                    update={"truncated": field.truncated or field.name in fields_truncated}
                )
                for field in fields
            ],
            raw=raw.text,
            raw_truncated=raw.truncated,
            body_truncated=body_truncated,
            detail_url=url_for("record_detail", entity=record.entity, record_id=record.id),
            thread_url=thread_url,
            parent_url=parent_url,
            is_match=item.is_match,
            depth=item.depth,
            group_id=item.group_id,
            boundary=item.boundary,
            focused=focus == record.id,
            target_label=ContentPreview.text(target_name or record.target, 240),
            target_url=url_for("target_detail", entity=record.entity, target=record.target),
        )
