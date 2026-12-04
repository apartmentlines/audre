"""Keep generated configuration fields and defaults aligned with their contracts."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel
import pytest

from audre.config.entities import EntityDefinition
from audre.config.initialize import Initializer
from audre.config.loader import TomlLoader
from audre.config.settings import ApplicationSettings
from audre.domain.contracts import Plan, Profile
from audre.domain.retrieval import FacebookRetrievalSettings, RedditRetrievalSettings
from audre.models.pydantic_backend.provider import CallSettings, PydanticProvider
from audre.plans.ai import AISettings


class TemplateCoverage:
    """Inspect active fields and commented examples without enabling optional behavior."""

    def __init__(self, model: type[BaseModel]) -> None:
        self.schema: dict[str, Any] = model.model_json_schema()

    def check(self, values: object, schema: dict[str, Any] | None = None, path: str = "") -> None:
        """Require every declared field, including nested models and dictionary values."""
        resolved = self.schema if schema is None else schema
        if "$ref" in resolved:
            resolved = self.schema["$defs"][resolved["$ref"].rsplit("/", 1)[-1]]
        for alternative in resolved.get("anyOf", []):
            if alternative.get("type") != "null":
                self.check(values, alternative, path)
        if isinstance(values, dict):
            properties = resolved.get("properties", {})
            missing = properties.keys() - values.keys()
            assert not missing, f"{path}: missing fields {sorted(missing)}"
            for name, child in properties.items():
                self.check(values[name], child, f"{path}.{name}")
            additional = resolved.get("additionalProperties")
            if isinstance(additional, dict):
                for name, value in values.items():
                    self.check(value, additional, f"{path}.{name}")
        if isinstance(values, list) and "items" in resolved:
            for index, value in enumerate(values):
                self.check(value, resolved["items"], f"{path}[{index}]")

    @staticmethod
    def examples(path: Path, *, ai: bool = False) -> dict[str, Any]:
        """Parse commented TOML assignments and tables along with active settings."""
        main, _, alternative = path.read_text().partition("# AI alternative:")
        content = f"# AI alternative:{alternative}" if ai else main
        return tomllib.loads(re.sub(r"(?m)^# (?=\[|[a-z_]+\s*=)", "", content))


@pytest.mark.parametrize(
    ("relative", "model"),
    [
        ("audre.toml", ApplicationSettings),
        ("profiles/default.toml", Profile),
        ("plans/collect_reddit.toml", Plan),
        ("plans/collect_facebook.toml", Plan),
        ("entities/reddit_subreddits.toml", EntityDefinition),
        ("entities/facebook_groups.toml", EntityDefinition),
    ],
)
def test_generated_templates_expose_all_fields(relative: str, model: type[BaseModel]) -> None:
    """Every configurable field is present as a setting or an optional example."""
    result = Initializer().initialize()
    path = Path(result.paths["config"]) / relative
    TemplateCoverage(model).check(TemplateCoverage.examples(path))


def test_generated_settings_use_model_defaults() -> None:
    """Starter application and collection settings explicitly retain runtime defaults."""
    result = Initializer().initialize()
    config = Path(result.paths["config"])
    loader = TomlLoader()
    application = loader.load(config / "audre.toml", ApplicationSettings)
    assert application == ApplicationSettings(paths=application.paths)
    for site, model in (
        ("reddit", RedditRetrievalSettings),
        ("facebook", FacebookRetrievalSettings),
    ):
        plan = loader.load(config / "plans" / f"collect_{site}.toml", Plan)
        assert plan.steps[0].settings == model().model_dump()
    profile = loader.load(config / "profiles/default.toml", Profile)
    assert profile == Profile(name="default", plans=["collect_facebook", "collect_reddit"])


@pytest.mark.parametrize(
    ("site", "model"),
    [("reddit", RedditRetrievalSettings), ("facebook", FacebookRetrievalSettings)],
)
def test_ai_alternative_exposes_settings(site: str, model: type[BaseModel]) -> None:
    """AI alternatives include conversation budgets, inference and tool settings."""
    result = Initializer().initialize()
    path = Path(result.paths["config"]) / "plans" / f"collect_{site}.toml"
    values = TemplateCoverage.examples(path, ai=True)["steps"]["settings"]
    TemplateCoverage(AISettings).check(values)
    TemplateCoverage(CallSettings).check(values["model_settings"])
    tool = values["tool_settings"][f"{site}_collect"]
    assert tool == model().model_dump()
    AISettings.model_validate(values)
    inference = values["model_settings"]
    provider_keys = set().union(*PydanticProvider.provider_settings.values())
    assert set(inference) == set(CallSettings.model_fields) | provider_keys
    CallSettings.model_validate(
        {name: value for name, value in inference.items() if name in CallSettings.model_fields}
    )
