"""Enforce coupled completion, truthful parent evidence, and checkpoint provenance."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from audre.domain.contracts import CollectedRecord
from audre.domain.targets import TargetMetadata
from audre.domain.retrieval import (
    ActivityCompletion,
    CollectionCompletion,
    CollectionScope,
    FacebookRetrievalSettings,
    FeedCompletion,
    FeedObservation,
    FeedTracking,
    IndividualExclusion,
    ParentRelationship,
    RedditRetrievalSettings,
    TargetCollection,
)

NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)
CUTOFF = NOW - timedelta(days=7)
TARGET = "https://www.reddit.com/r/fixture/"


def test_confirmed_activity_exclusions_preserve_sample_membership_without_inventing_records() -> (
    None
):
    """An explicit unavailable discussion can occupy a sample slot but cannot advance a feed."""
    completion = CollectionCompletion(
        scope=CollectionScope(
            entity="facebook_groups", site="facebook", target="https://www.facebook.com/groups/123/"
        ),
        requested_target="https://www.facebook.com/groups/123/",
        source_target_id="123",
        run_start=NOW,
        metadata=TargetMetadata(
            target="https://www.facebook.com/groups/123/",
            observed_at=NOW,
            name="Fixture",
            description="",
            source_created_at=None,
            member_count=10,
        ),
        passes=[
            FeedCompletion(pass_name="posts", cutoff=CUTOFF, reason="feed_exhausted"),
            ActivityCompletion(
                requested_posts=1,
                cutoff=CUTOFF,
                reason="activity_count_reached",
                source_identities=["missing"],
            ),
        ],
        exclusions=[
            IndividualExclusion(source_identity="missing", reason="unavailable", verified_at=NOW)
        ],
    )
    assert TargetCollection(completion=completion).records == []
    without_proof = completion.model_copy(update={"exclusions": []})
    with pytest.raises(ValidationError, match="matching staged post"):
        TargetCollection(completion=without_proof)
    feed_claim = completion.model_copy(
        update={
            "passes": [
                FeedCompletion(
                    pass_name="posts",
                    cutoff=CUTOFF,
                    reason="feed_exhausted",
                    observations=[FeedObservation(source_identity="missing", created_at=NOW)],
                ),
                completion.passes[1],
            ]
        }
    )
    with pytest.raises(ValidationError, match="matching staged record"):
        TargetCollection(completion=feed_claim)


class CollectionFixture:
    """Build coupled results with independent post and comment observations."""

    @staticmethod
    def result() -> TargetCollection:
        """Include a context record newer than either feed's eligible observations."""
        records = [
            CollectedRecord(
                entity="discussion",
                target=TARGET,
                source_identity=identity,
                source_parent_identity=None if node_type == "post" else "old-post",
                source_posted_at=created,
                retrieved_at=NOW,
                payload={"node_type": node_type, "id": identity},
            )
            for identity, node_type, created in (
                ("new-post", "post", NOW - timedelta(hours=3)),
                ("comment", "comment", CUTOFF),
                ("old-post", "post", CUTOFF - timedelta(days=100)),
                ("context-reply", "comment", NOW + timedelta(minutes=1)),
            )
        ]
        completion = CollectionCompletion(
            scope=CollectionScope(entity="discussion", site="reddit", target=TARGET),
            requested_target=TARGET,
            source_target_id="fixture",
            run_start=NOW,
            metadata=TargetMetadata(
                target=TARGET,
                observed_at=NOW,
                name="Fixture",
                description="",
                source_created_at=None,
                member_count=10,
            ),
            passes=[
                FeedCompletion(
                    pass_name="posts",
                    cutoff=CUTOFF,
                    reason="cutoff_reached",
                    boundary_timestamp=CUTOFF - timedelta(seconds=1),
                    observations=[
                        FeedObservation(
                            source_identity="new-post", created_at=NOW - timedelta(hours=3)
                        )
                    ],
                ),
                FeedCompletion(
                    pass_name="comments",
                    cutoff=CUTOFF,
                    reason="feed_exhausted",
                    observations=[FeedObservation(source_identity="comment", created_at=CUTOFF)],
                ),
            ],
        )
        return TargetCollection(records=records, completion=completion)


def test_site_settings_validate_coverage_and_operational_limits() -> None:
    """Defaults match the spec and site-specific controls cannot leak across adapters."""
    reddit = RedditRetrievalSettings()
    facebook = FacebookRetrievalSettings()
    assert reddit.historical_backstop_days == facebook.historical_backstop_days == 3
    assert reddit.timestamp_overlap_hours == facebook.timestamp_overlap_hours == 24
    assert reddit.collection_timeout_seconds == 3600
    assert facebook.recent_activity_posts == 25
    for values in (
        {"recent_activity_posts": 25},
        {"historical_backstop_days": 0},
        {"historical_backstop_days": True},
        {"timestamp_overlap_hours": -1},
        {"collection_timeout_seconds": float("inf")},
        {"collection_timeout_seconds": float("nan")},
    ):
        with pytest.raises(ValidationError):
            RedditRetrievalSettings.model_validate(values)
    with pytest.raises(ValidationError):
        FacebookRetrievalSettings(recent_activity_posts=0)


def test_coupled_result_excludes_context_from_feed_checkpoint() -> None:
    """Old roots and newer incidental replies do not contaminate chronological tracking."""
    result = CollectionFixture.result()
    restored = TargetCollection.model_validate_json(result.model_dump_json())
    assert len(restored.records) == 4
    timestamps = {
        item.pass_name: item.newest_timestamp
        for item in restored.completion.passes
        if isinstance(item, FeedCompletion)
    }
    assert timestamps == {"posts": NOW - timedelta(hours=3), "comments": CUTOFF}


def test_missing_or_wrong_pass_never_forms_successful_result() -> None:
    """A post-only result and an activity substitute cannot certify Reddit completion."""
    result = CollectionFixture.result()
    for passes in (
        result.completion.passes[:1],
        [result.completion.passes[0], result.completion.passes[0]],
        [
            result.completion.passes[0],
            ActivityCompletion(requested_posts=25, cutoff=CUTOFF, reason="feed_exhausted"),
        ],
    ):
        with pytest.raises(ValidationError):
            CollectionCompletion.model_validate(result.completion.model_dump() | {"passes": passes})


def test_checkpoint_observations_require_correct_staged_source_records() -> None:
    """Candidates cannot advance tracking without matching, scoped, deduplicated records."""
    result = CollectionFixture.result()
    mismatched_time = result.records[0].model_copy(update={"source_posted_at": CUTOFF})
    mismatched_scope = result.records[0].model_copy(update={"entity": "different"})
    wrong_kind = result.records[0].model_copy(update={"payload": {"node_type": "comment"}})
    for records in (
        result.records[1:],
        result.records + result.records[:1],
        [mismatched_time, *result.records[1:]],
        [mismatched_scope, *result.records[1:]],
        [wrong_kind, *result.records[1:]],
    ):
        with pytest.raises(ValidationError):
            TargetCollection(records=records, completion=result.completion)


def test_second_precision_feed_evidence_preserves_finer_record_times() -> None:
    """The same source second can support finer context time, but never a different second or future item."""
    result = CollectionFixture.result()
    comments = result.completion.passes[1]
    assert isinstance(comments, FeedCompletion)
    comments.observations = [
        FeedObservation(source_identity="comment", created_at=CUTOFF, precision="second")
    ]
    records = [record.model_copy(deep=True) for record in result.records]
    records[1].source_posted_at = CUTOFF + timedelta(microseconds=853000)
    verified = TargetCollection(records=records, completion=result.completion)
    assert verified.records[1].source_posted_at == CUTOFF + timedelta(microseconds=853000)
    assert comments.newest_timestamp == CUTOFF
    records[1].source_posted_at = CUTOFF + timedelta(seconds=1)
    with pytest.raises(ValidationError, match="matching staged"):
        TargetCollection(records=records, completion=result.completion)
    comments.observations = [
        FeedObservation(source_identity="comment", created_at=NOW, precision="second")
    ]
    records[1].source_posted_at = NOW + timedelta(microseconds=1)
    with pytest.raises(ValidationError, match="exceeds the run boundary"):
        TargetCollection(records=records, completion=result.completion)
    with pytest.raises(ValidationError, match="no fractional"):
        FeedObservation(
            source_identity="comment",
            created_at=NOW + timedelta(microseconds=1),
            precision="second",
        )


def test_feed_completion_requires_a_strictly_older_boundary() -> None:
    """Timestamp equality remains inside the window and future observations are rejected."""
    result = CollectionFixture.result()
    original = result.completion.passes[0].model_dump()
    with pytest.raises(ValidationError, match="strictly older"):
        FeedCompletion.model_validate(original | {"boundary_timestamp": CUTOFF})
    future = FeedCompletion.model_validate(
        original
        | {
            "observations": [
                FeedObservation(source_identity="future", created_at=NOW + timedelta(seconds=1))
            ]
        }
    )
    with pytest.raises(ValidationError, match="run boundary"):
        CollectionCompletion.model_validate(
            result.completion.model_dump() | {"passes": [future, result.completion.passes[1]]}
        )


def test_verified_empty_feeds_still_require_both_passes_and_provenance() -> None:
    """Zero new items is valid completion without inventing a checkpoint timestamp."""
    result = CollectionFixture.result()
    completion = CollectionCompletion.model_validate(
        result.completion.model_dump()
        | {
            "passes": [
                FeedCompletion(pass_name=kind, cutoff=CUTOFF, reason="feed_exhausted")
                for kind in ("posts", "comments")
            ]
        }
    )
    empty = TargetCollection(completion=completion)
    assert empty.records == []
    tracking = FeedTracking(last_completed_run=NOW, publication_id=1)
    assert tracking.newest_timestamp is None
    for values in (
        {"newest_timestamp": NOW},
        {"last_completed_run": NOW},
        {"publication_id": 1},
        {
            "newest_timestamp": NOW + timedelta(seconds=1),
            "last_completed_run": NOW,
            "publication_id": 1,
        },
    ):
        with pytest.raises(ValidationError):
            FeedTracking.model_validate(values)


def test_facebook_sample_counts_distinct_posts_and_requires_both_passes() -> None:
    """A complete sample counts overlap once and must be supported by staged posts."""
    base = CollectionFixture.result()
    evidence = base.completion.model_dump()
    target = "https://www.facebook.com/groups/123/"
    evidence["scope"] = CollectionScope(entity="discussion", site="facebook", target=target)
    evidence["source_target_id"] = "123"
    evidence["requested_target"] = target
    evidence["metadata"] = base.completion.metadata.model_copy(update={"target": target})
    evidence["passes"] = [
        base.completion.passes[0],
        ActivityCompletion(
            requested_posts=2,
            cutoff=CUTOFF,
            reason="activity_count_reached",
            source_identities=["new-post", "old-post"],
        ),
    ]
    completion = CollectionCompletion.model_validate(evidence)
    records = [record.model_copy(update={"target": target}) for record in base.records]
    with pytest.raises(ValidationError, match="outside the source window"):
        TargetCollection(records=records, completion=completion)
    records = [
        (
            record.model_copy(update={"source_posted_at": CUTOFF})
            if record.source_identity == "old-post"
            else record
        )
        for record in records
    ]
    result = TargetCollection(records=records, completion=completion)
    assert len(result.records) == 4
    for identities in (["new-post"], ["new-post", "new-post"], ["a", "b", "c"]):
        with pytest.raises(ValidationError):
            ActivityCompletion(
                requested_posts=2,
                cutoff=CUTOFF,
                reason="activity_count_reached",
                source_identities=identities,
            )


def test_target_evidence_cannot_cross_site_or_community_boundaries() -> None:
    """Verified empty results still require an internally consistent community identity."""
    with pytest.raises(ValidationError, match="canonical URL"):
        CollectionScope(entity="discussion", site="facebook", target=TARGET)
    result = CollectionFixture.result()
    with pytest.raises(ValidationError, match="Source target identity"):
        CollectionCompletion.model_validate(
            result.completion.model_dump() | {"source_target_id": "other"}
        )


@pytest.mark.parametrize(
    "boundary,count",
    [(None, 0), (CUTOFF, 0), (NOW, 0), (CUTOFF - timedelta(seconds=1), 2)],
)
def test_activity_window_requires_evidence_that_precedes_the_count_limit(
    boundary: datetime | None,
    count: int,
) -> None:
    """Neither an in-window post nor an already-full sample proves a window stop."""
    with pytest.raises(ValidationError):
        ActivityCompletion(
            requested_posts=2,
            cutoff=CUTOFF,
            reason="window_reached",
            boundary_timestamp=boundary,
            source_identities=[str(index) for index in range(count)],
        )


def test_activity_window_completion_retains_the_observed_older_boundary() -> None:
    """An explicit older post justifies a short sample without claiming feed exhaustion."""
    completion = ActivityCompletion(
        requested_posts=25,
        cutoff=CUTOFF,
        reason="window_reached",
        boundary_timestamp=CUTOFF - timedelta(seconds=1),
        source_identities=["eligible"],
    )
    assert len(completion.source_identities) == 1
    with pytest.raises(ValidationError, match="requires window completion"):
        ActivityCompletion.model_validate(completion.model_dump() | {"reason": "feed_exhausted"})


def test_unavailable_parent_needs_known_ancestry_and_dated_evidence() -> None:
    """Unavailable ancestors cannot be replaced by invented roots or undated guesses."""
    relationship = ParentRelationship(
        status="unavailable",
        source_parent_identity="missing-comment",
        source_root_identity="old-post",
        unavailable_reason="removed",
        verified_at=NOW,
    )
    for update in (
        {"source_parent_identity": None},
        {"source_root_identity": None},
        {"unavailable_reason": None},
        {"verified_at": None},
        {"status": "root"},
        {"status": "resolved"},
    ):
        with pytest.raises(ValidationError):
            ParentRelationship.model_validate(relationship.model_dump() | update)
