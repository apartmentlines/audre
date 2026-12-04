"""Bound safe execution replay without multiplying SDK retries or violating server waits."""

from __future__ import annotations

import math
from random import Random

from audre.config.settings import ExecutionSettings
from audre.domain.errors import AudreError, ErrorCategory
from audre.plans.pipeline import PreparedPlan
from audre.plans.steps import StepLibrary


class RetryPolicy:
    """Require explicit safety declarations and finite cumulative wait and attempt budgets."""

    def __init__(
        self, settings: ExecutionSettings, library: StepLibrary, random: Random | None = None
    ) -> None:
        self.settings: ExecutionSettings = settings
        self.library: StepLibrary = library
        self.random: Random = random or Random()

    def safe(self, plan: PreparedPlan) -> bool:
        """AI replay safety includes every tool it is allowed to dispatch."""
        return all(
            step.registration.retry_safe
            and all(self.library.tools.resolve(name).retry_safe for name in step.definition.tools)
            for step in plan.steps
        )

    def delay(self, error: AudreError, attempt: int, waited: float, plan: PreparedPlan) -> float:
        """Return an allowed server-respecting delay or fail without another execution."""
        if error.category != ErrorCategory.TRANSIENT or not self.safe(plan):
            raise error
        if attempt >= self.settings.max_attempts:
            raise AudreError(
                "Execution exhausted its transient retry attempts", ErrorCategory.EXHAUSTED
            ) from error
        delay = min(
            self.settings.max_backoff_seconds,
            self.settings.initial_backoff_seconds * 2 ** (attempt - 1),
        )
        delay *= self.random.uniform(
            1 - self.settings.jitter_fraction, 1 + self.settings.jitter_fraction
        )
        delay = min(delay, self.settings.max_backoff_seconds)
        delay = max(delay, error.retry_after or 0)
        if not math.isfinite(delay) or waited + delay > self.settings.max_retry_wait_seconds:
            raise AudreError(
                "Execution exhausted its retry wait budget", ErrorCategory.EXHAUSTED
            ) from error
        return delay
