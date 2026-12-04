"""Inspect local configuration without opening databases, sessions or credential files."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from pydantic import JsonValue
from rich.console import Group, RenderableType
from rich.syntax import Syntax
from rich.text import Text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
import tomli_w

from audre.config.entities import EntityLoader
from audre.config.loader import ConfigurationLoader
from audre.config.settings import ApplicationSettings
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import JsonObject
from audre.domain.errors import ConfigurationError
from audre.sites.registry import Sites


class ConfigurationView:
    """Expose resolved definitions and concise inventories from one configuration directory."""

    def __init__(self, root: Path) -> None:
        self.root: Path = root
        self.loader: ConfigurationLoader = ConfigurationLoader(root)

    def inspect(
        self, group: str, name: str | None = None, *, exclude_none: bool = False
    ) -> JsonObject:
        """Read one group and redact credential-shaped values before presentation."""
        if group == "settings":
            path = self.root / "audre.toml"
            settings = self.loader.toml.load(path, ApplicationSettings)
            if settings.database.url:
                try:
                    settings.database.url = make_url(settings.database.url).render_as_string(
                        hide_password=True
                    )
                except ArgumentError as exc:
                    raise ConfigurationError(f"{path}: database.url: invalid database URL") from exc
            values = settings.model_dump(mode="json", exclude_none=exclude_none)
            if name is not None:
                if name not in values:
                    raise ConfigurationError(f"Unknown audre.toml section: {name}")
                values = {name: values[name]}
            data: JsonObject = {"group": group, "path": str(path), "settings": values}
        elif group in {"sites", "profiles", "entities", "plans"}:
            names = (
                [name]
                if name is not None
                else (
                    list(Sites.builtins().names())
                    if group == "sites"
                    else sorted(path.stem for path in (self.root / group).glob("*.toml"))
                )
            )
            data = {
                "group": group,
                "path": str(self.root / group) if group != "sites" else "built-in sites",
                "detailed": name is not None,
                "items": [
                    self.item(group, item, detailed=name is not None, exclude_none=exclude_none)
                    for item in names
                ],
            }
        else:
            raise ConfigurationError(f"Unknown configuration group: {group}")
        clean = SecretRedactor().data(data)
        assert isinstance(clean, dict)
        return clean

    def item(
        self, group: str, name: str, *, detailed: bool, exclude_none: bool = False
    ) -> JsonObject:
        """Include full resolved definitions on detail views and targets in every plan view."""
        if group == "sites":
            site = Sites.builtins().resolve(name)
            values: JsonObject = {"name": name, "login_url": site.login_url}
            if detailed:
                values["collection_settings"] = site.collection_settings().model_dump(
                    mode="json", exclude_none=exclude_none
                )
            return values
        category: Literal["profiles", "plans", "entities"]
        if group == "profiles":
            category = "profiles"
            values = self.loader.profile(name).model_dump(mode="json", exclude_none=exclude_none)
        elif group == "plans":
            category = "plans"
            values = self.loader.plan(name).model_dump(mode="json", exclude_none=exclude_none)
            if not detailed:
                values = {key: values[key] for key in ("name", "sites", "entities", "targets")}
        else:
            category = "entities"
            values = (
                EntityLoader(self.root)
                .load(name)
                .model_dump(mode="json", exclude_none=exclude_none)
            )
            if not detailed:
                values = {
                    key: values[key]
                    for key in ("name", "display_name", "parent", "schema_version")
                    if key in values
                }
        return {"path": str(self.loader.path(category, name)), **values}

    @classmethod
    def render(cls, data: JsonObject) -> Group:
        """Render labeled code blocks through the terminal's native color palette."""
        return Group(*cls.blocks(data))

    @classmethod
    def blocks(cls, data: JsonObject) -> Iterator[RenderableType]:
        """Separate definitions so each code block remains an independent document."""
        yield Text(f"{str(data['group']).capitalize()}: {data['path']}", style="bold cyan")
        settings = data.get("settings")
        if isinstance(settings, dict):
            yield cls.syntax(settings)
            return
        items = data.get("items")
        if not isinstance(items, list) or not items:
            yield Text("No items.", style="dim")
            return
        for item in items:
            if isinstance(item, dict):
                yield Text(f"\n{item['name']}", style="bold")
                if item.get("path"):
                    yield Text(str(item["path"]), style="dim")
                yield cls.syntax({key: value for key, value in item.items() if key != "path"})

    @classmethod
    def syntax(cls, values: JsonObject) -> Syntax:
        """Prefer TOML; preserve explicit nulls in arbitrary object values using YAML."""
        try:
            code, lexer = tomli_w.dumps(values), "toml"
        except TypeError:
            code, lexer = "\n".join(cls.fields(values, "")), "yaml"
        return Syntax(
            code.rstrip(),
            lexer,
            theme="ansi_dark",
            word_wrap=True,
            padding=(0, 2),
        )

    @classmethod
    def fields(cls, values: JsonObject, indent: str) -> Iterator[str]:
        """Encode JSON values as YAML without losing nulls, empty objects or literal strings."""
        for key, value in values.items():
            key = cls.scalar(key)
            if isinstance(value, dict) and value:
                yield f"{indent}{key}:"
                yield from cls.fields(value, indent + "  ")
            elif isinstance(value, list) and value:
                yield f"{indent}{key}:"
                for item in value:
                    if isinstance(item, dict) and item:
                        yield f"{indent}  -"
                        yield from cls.fields(item, indent + "    ")
                    else:
                        yield f"{indent}  - {cls.scalar(item)}"
            else:
                yield f"{indent}{key}: {cls.scalar(value)}"

    @staticmethod
    def scalar(value: JsonValue) -> str:
        """Use JSON's YAML-compatible scalar syntax for quoting and control characters."""
        return json.dumps(value, ensure_ascii=False)
