"""Verify the installed process entry point and selected dependency interfaces."""

from __future__ import annotations

import importlib
import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "camoufox.sync_api",
        "pydantic_ai.direct",
        "cmd2",
        "sqlalchemy",
        "alembic.config",
        "authlib.integrations.flask_oauth2",
        "mcp",
    ],
)
def test_dependency_import(module: str) -> None:
    """Exercise Python 3.14 imports, including binary/transitive dependencies."""
    assert importlib.import_module(module)


def test_installed_entry_point() -> None:
    """The installed process reports the package version."""
    version = subprocess.run(
        [sys.executable, "-m", "audre", "--version"], capture_output=True, text=True, check=True
    )
    assert version.stdout.strip() == "AUDRE 0.1.0"
