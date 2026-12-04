"""Validate source collection evidence and mandatory discussion passes before publication."""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from audre.domain.contracts import CollectedRecord, Contract, Name, Nonempty
from audre.domain.targets import TargetMetadata


class RetrievalSettings(Contract):
    """Control chronological coverage and operational exhaustion independently."""

    historical_backstop_days: int = Field(default=3, ge=1, le=3650, strict=True)
    timestamp_overlap_hours: int = Field(default=24, ge=0, le=8760, strict=True)
    collection_timeout_seconds: float = Field(default=3600, gt=0, allow_inf_nan=False)


class RedditRetrievalSettings(RetrievalSettings):
    """Require both subreddit feeds within the configured time window."""

    confirm_mature_content: bool = Field(default=False, strict=True)


class FacebookRetrievalSettings(RetrievalSettings):
    """Cap the Recent Activity sample inside the chronological post window."""

    recent_activity_posts: int = Field(default=25, ge=1, le=1000, strict=True)


class CollectionScope(Contract):
    """Identify one entity's canonical community independently of profile or plan."""

    entity: Name
    site: Name
    target: Nonempty

    @model_validator(mode="after")
    def canonical_site_target(self) -> Self:
        """Reject ambiguous targets and cross-site completion evidence."""
        patterns = {
            "reddit": r"https://www\.reddit\.com/r/[a-z0-9_]+/",
            "facebook": r"https://www\.facebook\.com/groups/[A-Za-z0-9._-]+/",
        }
        pattern = patterns.get(self.site)
        if pattern is not None and re.fullmatch(pattern, self.target) is None:
            raise ValueError("Collection scope requires a canonical URL for its site")
        return self


class FeedTracking(Contract):
    """Represent committed source coverage, never a resumable browser position."""

    newest_timestamp: AwareDatetime | None = None
    last_completed_run: AwareDatetime | None = None
    publication_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def consistent_completion(self) -> Self:
        """Require provenance for completed coverage, including empty feeds."""
        if (self.last_completed_run is None) != (self.publication_id is None):
            raise ValueError("Completed feed tracking requires publication provenance")
        if self.newest_timestamp is not None:
            if self.last_completed_run is None:
                raise ValueError("A feed timestamp requires successful completion")
            if self.newest_timestamp > self.last_completed_run:
                raise ValueError("A feed timestamp cannot exceed its completed run boundary")
        return self


class FeedObservation(Contract):
    """Identify an eligible item actually observed in its chronological feed."""

    source_identity: Nonempty
    created_at: AwareDatetime
    precision: Literal["exact", "second"] = "exact"

    @model_validator(mode="after")
    def source_precision(self) -> Self:
        """Whole-second source evidence cannot claim an unobserved fractional timestamp."""
        if self.precision == "second" and self.created_at.microsecond:
            raise ValueError("Whole-second feed observations must have no fractional timestamp")
        return self

    def matches(self, timestamp: datetime | None) -> bool:
        """Permit finer discussion timestamps only inside the observed source second."""
        if timestamp is None:
            return False
        return (
            self.created_at <= timestamp < self.created_at + timedelta(seconds=1)
            if self.precision == "second"
            else timestamp == self.created_at
        )


class FeedCompletion(Contract):
    """Describe verified chronological completion and the eligible staged items."""

    pass_name: Name
    cutoff: AwareDatetime
    reason: Literal["cutoff_reached", "feed_exhausted"]
    boundary_timestamp: AwareDatetime | None = None
    observations: list[FeedObservation] = Field(default_factory=list)

    @property
    def newest_timestamp(self) -> datetime | None:
        """Propose a checkpoint using feed observations alone, not context records."""
        return max((item.created_at for item in self.observations), default=None)

    @model_validator(mode="after")
    def valid_boundary(self) -> Self:
        """Require an older boundary for cutoff completion and preserve timestamp ties."""
        if self.pass_name == "activity":
            raise ValueError("Activity uses distinct-sample completion, not chronological tracking")
        if self.reason == "cutoff_reached":
            if self.boundary_timestamp is None or self.boundary_timestamp >= self.cutoff:
                raise ValueError("Cutoff completion requires a strictly older source boundary")
        elif self.boundary_timestamp is not None:
            raise ValueError("Feed exhaustion has no cutoff boundary")
        identities = [item.source_identity for item in self.observations]
        if len(identities) != len(set(identities)):
            raise ValueError("A feed completion contains duplicate identities")
        if any(item.created_at < self.cutoff for item in self.observations):
            raise ValueError("A checkpoint candidate precedes the feed cutoff")
        return self


class ActivityCompletion(Contract):
    """Record a window-bounded Facebook refresh sample, including cross-pass overlap."""

    pass_name: Literal["activity"] = "activity"
    requested_posts: int = Field(ge=1, le=1000, strict=True)
    cutoff: AwareDatetime
    reason: Literal["activity_count_reached", "window_reached", "feed_exhausted"]
    boundary_timestamp: AwareDatetime | None = None
    source_identities: list[Nonempty] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_sample(self) -> Self:
        """Prevent duplicates or a short sample from masquerading as count completion."""
        count = len(self.source_identities)
        if count != len(set(self.source_identities)):
            raise ValueError("Activity sample identities must be distinct")
        if count > self.requested_posts:
            raise ValueError("Activity sample exceeds the requested post count")
        if self.reason == "activity_count_reached" and count != self.requested_posts:
            raise ValueError("Activity count completion requires the requested distinct posts")
        if self.reason == "window_reached":
            if self.boundary_timestamp is None or self.boundary_timestamp >= self.cutoff:
                raise ValueError("Activity window completion requires a strictly older post")
            if count == self.requested_posts:
                raise ValueError("Activity post limit was reached before the window boundary")
        elif self.boundary_timestamp is not None:
            raise ValueError("Activity post boundary requires window completion")
        return self


type PassCompletion = FeedCompletion | ActivityCompletion


class IndividualExclusion(Contract):
    """Record an unavailable item or unresolved ancestry exclusion without fabricating a record."""

    source_identity: Nonempty
    reason: Literal["deleted", "removed", "unavailable", "unresolved_parent"]
    verified_at: AwareDatetime


class CollectionCompletion(Contract):
    """Describe verified source passes, requiring both passes for the built-in discussions."""

    scope: CollectionScope
    requested_target: Nonempty
    source_target_id: Nonempty
    run_start: AwareDatetime
    passes: list[PassCompletion] = Field(min_length=1)
    metadata: TargetMetadata
    exclusions: list[IndividualExclusion] = Field(default_factory=list)

    @model_validator(mode="after")
    def complete_site_operation(self) -> Self:
        """Reject missing passes and observations newer than the fixed attempt boundary."""
        names = [item.pass_name for item in self.passes]
        if self.metadata.target != self.scope.target:
            raise ValueError("Target metadata disagrees with the canonical community")
        if self.metadata.observed_at < self.run_start:
            raise ValueError("Target metadata predates the collection attempt")
        if len(names) != len(set(names)):
            raise ValueError("Collection completion contains duplicate passes")
        if self.scope.site in {"reddit", "facebook"}:
            expected = {"posts", "comments" if self.scope.site == "reddit" else "activity"}
            if self.source_target_id != self.scope.target.rstrip("/").rsplit("/", 1)[-1]:
                raise ValueError("Source target identity disagrees with the canonical community")
            if set(names) != expected:
                raise ValueError("Collection requires both site-specific passes")
        excluded = [item.source_identity for item in self.exclusions]
        if len(excluded) != len(set(excluded)):
            raise ValueError("Confirmed individual exclusions must be deduplicated")
        for item in self.passes:
            if item.cutoff > self.run_start:
                raise ValueError("Feed cutoff exceeds the run boundary")
            if isinstance(item, FeedCompletion):
                if any(observed.created_at > self.run_start for observed in item.observations):
                    raise ValueError("Feed observation exceeds the run boundary")
        if self.scope.site == "facebook":
            posts = next(item for item in self.passes if item.pass_name == "posts")
            activity = next(item for item in self.passes if item.pass_name == "activity")
            if activity.cutoff != posts.cutoff:
                raise ValueError("Facebook activity and posts require the same source window")
        return self


class TargetCollection(Contract):
    """Keep staged records and their coupled completion evidence in one result."""

    records: list[CollectedRecord] = Field(default_factory=list)
    completion: CollectionCompletion

    @model_validator(mode="after")
    def supported_completion(self) -> Self:
        """Require every checkpoint/sample identity to have a matching staged record."""
        scope = self.completion.scope
        records = {record.source_identity: record for record in self.records}
        if len(records) != len(self.records):
            raise ValueError("Collected source identities must be deduplicated")
        if any(
            record.entity != scope.entity or record.target != scope.target
            for record in self.records
        ):
            raise ValueError("Collected record is outside the completed target scope")
        for item in self.completion.passes:
            if isinstance(item, FeedCompletion):
                for observed in item.observations:
                    record = records.get(observed.source_identity)
                    if record is None or not observed.matches(record.source_posted_at):
                        raise ValueError("Feed observation lacks a matching staged record")
                    if (
                        record.source_posted_at is not None
                        and record.source_posted_at > self.completion.run_start
                    ):
                        raise ValueError(
                            "Feed observation's staged source timestamp exceeds the run boundary"
                        )
                    expected_kind = "post" if item.pass_name == "posts" else "comment"
                    if (
                        scope.site in {"reddit", "facebook"}
                        and record.payload.get("node_type") != expected_kind
                    ):
                        raise ValueError("Feed observation has the wrong source node type")
            else:
                excluded = {proof.source_identity for proof in self.completion.exclusions}
                for identity in item.source_identities:
                    record = records.get(identity)
                    if record is None and identity in excluded:
                        continue
                    if record is None or record.payload.get("node_type") != "post":
                        raise ValueError("Activity sample lacks a matching staged post")
                    if (
                        record.source_posted_at is None
                        or not item.cutoff <= record.source_posted_at <= self.completion.run_start
                    ):
                        raise ValueError("Activity post is outside the source window")
        return self


class ParentRelationship(Contract):
    """Distinguish real roots, resolvable ancestry, and confirmed unavailable parents."""

    status: Literal["root", "resolved", "unavailable"]
    source_parent_identity: Nonempty | None = None
    source_root_identity: Nonempty | None = None
    unavailable_reason: Literal["deleted", "removed", "unavailable"] | None = None
    verified_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def explicit_evidence(self) -> Self:
        """Require explicit source references and dated evidence for unresolved ancestry."""
        if self.status == "root":
            if self.source_parent_identity is not None or self.source_root_identity is not None:
                raise ValueError("Root relationships cannot name ancestors")
        elif self.source_parent_identity is None or self.source_root_identity is None:
            raise ValueError("Child relationships require explicit parent and root identities")
        if self.status == "unavailable":
            if self.unavailable_reason is None or self.verified_at is None:
                raise ValueError("Unavailable parents require explicit dated source evidence")
        elif self.unavailable_reason is not None or self.verified_at is not None:
            raise ValueError("Availability evidence applies only to unavailable parents")
        return self
