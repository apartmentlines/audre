"""Describe the executing software and non-secret settings without reading credential files."""

from __future__ import annotations

import platform
from importlib.metadata import version

from audre.config.paths import Setup
from audre.domain.contracts import JsonObject


class RuntimeMetadata:
    """Capture installation versions and configured defaults for diagnostic interpretation."""

    @staticmethod
    def snapshot(setup: Setup) -> JsonObject:
        """Exclude database credentials; event/export writers apply their redactor afterward."""
        return {
            "python": platform.python_version(),
            "dependencies": {
                name: version(name)
                for name in (
                    "audre",
                    "camoufox",
                    "playwright",
                    "pydantic",
                    "pydantic-ai-slim",
                    "SQLAlchemy",
                    "cmd2",
                )
            },
            "configuration": setup.settings.model_dump(mode="json", exclude={"database"}),
        }
