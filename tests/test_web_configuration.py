"""Verify local reader configuration independently of serving or collection."""

from __future__ import annotations

import tomllib
from importlib.resources import files

from pydantic import ValidationError
import pytest

from audre.config.settings import ApplicationSettings, WebSettings


def test_web_defaults_match_packaged_template() -> None:
    """Absent settings and a generated installation use identical reader defaults."""
    template = files("audre.config").joinpath("templates/application.toml").read_text()
    assert ApplicationSettings.model_validate(tomllib.loads(template)).web == WebSettings()
    assert ApplicationSettings().web == WebSettings()
    assert WebSettings().model_dump() == {
        "listen_address": "127.0.0.1",
        "port": 8001,
        "page_size": 50,
        "max_context_records": 2000,
        "max_response_bytes": 4_000_000,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("port", 0),
        ("port", 65536),
        ("page_size", 0),
        ("page_size", 201),
        ("max_context_records", 199),
        ("max_context_records", 20001),
        ("max_response_bytes", 65535),
        ("max_response_bytes", 32_000_001),
        ("listen_address", ""),
        ("unknown", 1),
    ],
)
def test_web_rejects_invalid_resource_limits(field: str, value: object) -> None:
    """Resource limits cannot silently expand or discard misspelled settings."""
    with pytest.raises(ValidationError):
        WebSettings.model_validate({field: value})


def test_listener_scope_is_validated_only_when_serving() -> None:
    """Unrelated operations may load configuration without starting a listener."""
    assert ApplicationSettings(web=WebSettings(listen_address="0.0.0.0")).web.port == 8001
