"""Validate installation settings separately from operation-specific needs."""

from __future__ import annotations

from pathlib import Path
import platform
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from urllib.parse import urlsplit

from audre.domain.contracts import Contract, ModelSelection
from audre.domain.errors import ConfigurationError
from audre.domain.severity import SeverityName
from audre.config.rate_limits import RateLimitSettings


class SavedPaths(Contract):
    """Absolute persisted directory choices, never an installation pointer."""

    data_dir: Path | None = None
    state_dir: Path | None = None
    cache_dir: Path | None = None

    @model_validator(mode="after")
    def absolute_paths(self) -> Self:
        """Reject relative saved paths whose meaning would depend on cwd."""
        for name in ("data_dir", "state_dir", "cache_dir"):
            path = getattr(self, name)
            if path is not None and not path.is_absolute():
                raise ValueError(f"{name} must be absolute")
        return self


class DatabaseSettings(Contract):
    """Optional explicit database URL; otherwise derive SQLite from data_dir."""

    url: str | None = Field(default=None, repr=False, min_length=1)


class BrowserSettings(Contract):
    """Match generated browser identities to the operating system running AUDRE."""

    # TODO: Implement additional identity modes when their behavior and use cases are defined.
    identity_mode: Literal["host"] = "host"

    def camoufox_os(self) -> Literal["linux", "macos", "windows"]:
        """Resolve the host OS; reject unsupported hosts instead of drawing another identity."""
        match platform.system():
            case "Linux":
                return "linux"
            case "Darwin":
                return "macos"
            case "Windows":
                return "windows"
            case _:
                raise ConfigurationError("Host browser identity requires Linux, macOS, or Windows")


class DiagnosticsSettings(Contract):
    """Independent age-based retention and opt-in sensitive-content capture."""

    record_level: SeverityName = "debug"
    event_retention_days: int = Field(default=7, ge=1)
    run_retention_days: int = Field(default=30, ge=1)
    artifact_retention_days: int = Field(default=7, ge=1)
    delete_events: bool = True
    delete_artifacts: bool = True
    screenshots: bool = False
    snapshots: bool = False
    traces: bool = False


class MCPSettings(Contract):
    """Local listener defaults; a public origin is required only when serving."""

    listen_address: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=8000, ge=1, le=65535)
    public_base_url: str | None = None


class WebSettings(Contract):
    """Bound local browsing resources; listener validation belongs to web startup."""

    listen_address: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=8001, ge=1, le=65535)
    page_size: int = Field(default=50, ge=1, le=200)
    max_context_records: int = Field(default=2000, ge=200, le=20000)
    max_response_bytes: int = Field(default=4_000_000, ge=65536, le=32_000_000)


class MeilisearchSettings(Contract):
    """Opt into a rebuildable search index without exposing its credential."""

    enabled: bool = False
    http_address: str = "http://localhost:7700"
    master_key: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)

    @field_validator("http_address")
    @classmethod
    def address(cls, value: str) -> str:
        """Normalize local addresses and reject embedded credentials or URL parameters."""
        value = value.strip()
        if "://" not in value:
            value = f"http://{value}"
        try:
            parts = urlsplit(value)
            valid = (
                parts.scheme in {"http", "https"}
                and parts.hostname
                and not parts.username
                and not parts.password
                and not parts.query
                and not parts.fragment
                and parts.path in {"", "/"}
            )
            parts.port
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Use an HTTP(S) server address without credentials or a path")
        return value.rstrip("/")


class ProviderSettings(Contract):
    """Non-secret transport settings; credentials use fixed environment names."""

    base_url: str | None = None
    timeout_seconds: float = Field(default=60, gt=0, le=600)


class ModelsSettings(ModelSelection):
    """Global defaults and separately scoped provider transport settings."""

    openai: ProviderSettings = Field(default_factory=ProviderSettings)
    anthropic: ProviderSettings = Field(default_factory=ProviderSettings)
    google: ProviderSettings = Field(default_factory=ProviderSettings)
    openrouter: ProviderSettings = Field(default_factory=ProviderSettings)


class ExecutionSettings(Contract):
    """Bound worker count, replay attempts, server waits and authentication recovery."""

    max_workers: int = Field(default=4, ge=1, le=32)
    max_attempts: int = Field(default=3, ge=1, le=20)
    initial_backoff_seconds: float = Field(default=2, gt=0, le=300)
    max_backoff_seconds: float = Field(default=60, gt=0, le=3600)
    max_retry_wait_seconds: float = Field(default=300, gt=0, le=86400)
    jitter_fraction: float = Field(default=0.2, ge=0, le=1)
    max_auth_recoveries: int = Field(default=2, ge=1, le=10)


class ApplicationSettings(Contract):
    """Installation settings shared by CLI, collection and MCP."""

    paths: SavedPaths = Field(default_factory=SavedPaths)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    diagnostics: DiagnosticsSettings = Field(default_factory=DiagnosticsSettings)
    mcp: MCPSettings = Field(default_factory=MCPSettings)
    web: WebSettings = Field(default_factory=WebSettings)
    meilisearch: MeilisearchSettings = Field(default_factory=MeilisearchSettings)
    models: ModelsSettings = Field(default_factory=ModelsSettings)
    execution: ExecutionSettings = Field(default_factory=ExecutionSettings)
    rate_limits: RateLimitSettings = Field(default_factory=RateLimitSettings)
