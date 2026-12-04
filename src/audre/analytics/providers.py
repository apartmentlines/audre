"""Isolate optional metric extensions from generic counts and shared discussion statistics."""

from __future__ import annotations

from collections.abc import Sequence
import logging

from audre.analytics.contracts import (
    AggregatingProvider,
    AggregationContext,
    AnalyticsProvider,
    AnalyticsRecord,
    MetricAccumulator,
    MetricDefinition,
    MetricResult,
)
from audre.domain.contracts import Contract
from pydantic import Field

logger = logging.getLogger(__name__)


class ProviderResults(Contract):
    """Expose only complete optional measures, with scoped failure and eligibility notices."""

    definitions: list[MetricDefinition] = Field(default_factory=list)
    metrics: list[MetricResult] = Field(default_factory=list)
    supported_records: int = Field(default=0, ge=0)
    unsupported_records: int = Field(default=0, ge=0)
    unavailable: bool = False
    notice: str | None = None


class ProviderAggregation:
    """Run pure per-request accumulators without giving them database or presentation access."""

    BATCH_SIZE: int = 300
    MAX_METRICS: int = 32

    def __init__(
        self,
        provider: AnalyticsProvider | None,
        context: AggregationContext,
        *,
        registered_name: str | None = None,
    ) -> None:
        self.provider: AnalyticsProvider | None = provider
        self.provider_name: str = registered_name or type(provider).__name__
        self.context: AggregationContext = context.model_copy(deep=True)
        self.result: ProviderResults = ProviderResults()
        self.accumulator: MetricAccumulator | None = None
        if not isinstance(provider, AggregatingProvider):
            return
        try:
            if len(provider.metrics) > self.MAX_METRICS:
                raise ValueError("too many registered metrics")
            definitions = [
                MetricDefinition.model_validate(value.model_dump()) for value in provider.metrics
            ]
            if len({value.name for value in definitions}) != len(definitions):
                raise ValueError("duplicate metric names")
            self.result.definitions = definitions
            self.accumulator = provider.accumulator(context.model_copy(deep=True))
        except Exception:
            self._failed()

    def add(self, batch: Sequence[AnalyticsRecord]) -> None:
        """Validate batch bounds, detach inputs and abandon failed metrics rather than partial sums."""
        if len(batch) > self.BATCH_SIZE:
            raise ValueError("analytics batch exceeds 300 records")
        if self.accumulator is None or self.result.unavailable or self.provider is None:
            return
        try:
            supported = [
                value.model_copy(deep=True)
                for value in batch
                if self.provider.supports(value.schema_context.model_copy(deep=True))
            ]
            self.result.supported_records += len(supported)
            self.result.unsupported_records += len(batch) - len(supported)
            self.accumulator.add(supported)
        except Exception:
            self._failed(tuple(sorted({item.record.schema_version[:200] for item in batch}))[:8])

    def finish(self) -> ProviderResults:
        """Validate names, finite values, series limits and eligibility before exposing results."""
        if self.accumulator is None or self.result.unavailable:
            return self.result.model_copy(deep=True)
        try:
            values = self.accumulator.finish()
            if len(values) > self.MAX_METRICS:
                raise ValueError("too many metric results")
            metrics = [MetricResult.model_validate(value.model_dump()) for value in values]
            registered = {value.name for value in self.result.definitions}
            if len({value.name for value in metrics}) != len(metrics) or any(
                value.name not in registered
                or value.eligible_records > self.result.supported_records
                for value in metrics
            ):
                raise ValueError("invalid metric coverage or registration")
            self.result.metrics = metrics
            if self.result.unsupported_records:
                self.result.notice = "Additional metrics cover supported schemas only; other records retain generic counts."
        except Exception:
            self._failed()
        return self.result.model_copy(deep=True)

    def invalidate_classification(self, schema_version: str) -> None:
        """Omit custom measures when their selected-record kind inputs are unavailable."""
        if self.accumulator is not None and not self.result.unavailable:
            self._failed((schema_version[:200],))

    def _failed(self, schemas: tuple[str, ...] = ()) -> None:
        """Omit all affected custom measures and sanitize extension failures."""
        self.result.metrics = []
        self.result.unavailable = True
        self.result.notice = (
            "Additional source metrics unavailable; generic counts remain available."
        )
        logger.warning(
            "Additional analytics provider %r unavailable for entity %r schemas %r",
            self.provider_name,
            self.context.request.entity,
            schemas or ("aggregate",),
        )
