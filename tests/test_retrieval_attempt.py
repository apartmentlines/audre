"""Keep trusted collection receipts separate from mutable step/model output and retry state."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from audre.domain.errors import AudreError
from audre.sites.traversal import CollectionAttempt
from .test_retrieval_contracts import CollectionFixture, NOW
from .test_traversal import MonotonicClock


def test_completed_target_reuse_is_detached_and_retry_discards_only_temporary_receipts() -> None:
    """Tool output edits cannot rewrite source evidence, and replay never resets its budget."""
    source = CollectionFixture.result()
    clock = MonotonicClock()
    attempt = CollectionAttempt(NOW, clock)
    deadline = attempt.target(source.completion.scope, 100)
    attempt.remember(source)
    source.records[0].payload["id"] = "changed-output"
    scope = source.completion.scope
    cached = attempt.collected(scope.entity, scope.site, scope.target)
    assert cached is not None and cached.records[0].payload["id"] == "new-post"
    cached.records.clear()
    retained = attempt.collected(scope.entity, scope.site, scope.target)
    assert retained is not None and len(retained.records) == 4
    assert attempt.collected("other", scope.site, scope.target) is None
    with pytest.raises(AudreError, match="already completed"):
        attempt.remember(retained)
    clock.advance(40)
    attempt.begin_replay()
    assert attempt.collected(scope.entity, scope.site, scope.target) is None
    assert attempt.target(scope, 100) is deadline and deadline.elapsed == 40
    assert attempt.run_start == NOW


def test_incomplete_or_different_window_results_cannot_become_trusted_receipts() -> None:
    """Revalidate model copies at the trust boundary before any publication wiring uses them."""
    source = CollectionFixture.result()
    attempt = CollectionAttempt(NOW)
    partial = source.model_copy(
        update={
            "completion": source.completion.model_copy(
                update={"passes": source.completion.passes[:1]}
            )
        }
    )
    with pytest.raises(ValidationError):
        attempt.remember(partial)
    later = source.model_copy(
        update={
            "completion": source.completion.model_copy(
                update={
                    "run_start": NOW + timedelta(seconds=1),
                    "metadata": source.completion.metadata.model_copy(
                        update={"observed_at": NOW + timedelta(seconds=1)}
                    ),
                }
            )
        }
    )
    later = type(source).model_validate(later.model_dump())
    with pytest.raises(AudreError, match="different source window"):
        attempt.remember(later)
    assert not attempt.receipts


def test_reused_target_policy_cannot_change_between_steps_or_replays() -> None:
    """A cached smaller activity sample cannot satisfy a later, larger requested sample."""
    attempt = CollectionAttempt(NOW)
    scope = CollectionFixture.result().completion.scope
    attempt.require_policy(scope.entity, scope.site, scope.target, {"recent_activity_posts": 25})
    attempt.begin_replay()
    attempt.require_policy(scope.entity, scope.site, scope.target, {"recent_activity_posts": 25})
    with pytest.raises(AudreError, match="policy changed"):
        attempt.require_policy(
            scope.entity, scope.site, scope.target, {"recent_activity_posts": 50}
        )
