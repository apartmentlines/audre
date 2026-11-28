"""Exercise independent installations, precedence and per-command credentials."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from platformdirs import PlatformDirs

from audre.config.credentials import CredentialResolver
from audre.config.loader import ConfigurationLoader, TomlLoader
from audre.config.paths import ApplicationPaths, DirectoryOverrides, PathResolver
from audre.config.runtime import RunOverrides
from audre.config.settings import ApplicationSettings, BrowserSettings
from audre.domain.contracts import Profile
from audre.domain.errors import ConfigurationError


def test_default_paths_and_optional_settings(tmp_path: Path) -> None:
    """Fresh resolution needs neither models, credentials nor an MCP origin."""
    setup = PathResolver().resolve()
    assert setup.paths.config_dir == tmp_path / "config" / "audre"
    assert setup.paths.data_dir == tmp_path / "data" / "audre"
    assert setup.paths.state_dir == tmp_path / "state" / "audre"
    assert setup.paths.cache_dir == tmp_path / "cache" / "audre"
    assert setup.settings.models.provider is None
    assert setup.settings.models.model is None
    assert setup.settings.mcp.public_base_url is None
    assert setup.settings.browser.identity_mode == "host"
    assert not setup.paths.config_dir.exists()


@pytest.mark.parametrize(
    ("system", "expected"), [("Linux", "linux"), ("Darwin", "macos"), ("Windows", "windows")]
)
def test_host_browser_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str, expected: str
) -> None:
    """Resolve the configured identity mode using the current host OS."""
    config = tmp_path / "audre.toml"
    config.write_text('[browser]\nidentity_mode = "host"\n')
    settings = TomlLoader().load(config, ApplicationSettings)
    monkeypatch.setattr("audre.config.settings.platform.system", lambda: system)
    assert settings.browser.camoufox_os() == expected


def test_invalid_browser_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject unsupported configuration and hosts instead of selecting another OS."""
    config = tmp_path / "audre.toml"
    config.write_text('[browser]\nidentity_mode = "invalid"\n')
    with pytest.raises(ConfigurationError, match="browser.identity_mode"):
        TomlLoader().load(config, ApplicationSettings)
    monkeypatch.setattr("audre.config.settings.platform.system", lambda: "unsupported")
    with pytest.raises(ConfigurationError, match="Host browser identity requires"):
        BrowserSettings().camoufox_os()


def test_invalid_xdg_values_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """Relative XDG paths cannot redirect application storage into cwd."""
    for category in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.delenv(f"XDG_{category}_HOME")
    defaults = PathResolver().resolve().paths
    for category in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.setenv(f"XDG_{category}_HOME", "relative/invalid")
    assert PathResolver().resolve().paths == defaults


def test_uses_platformdirs_native_locations() -> None:
    """The resolver follows the selected platform implementation."""
    dirs = PlatformDirs("audre", appauthor=False)
    assert PathResolver().defaults == ApplicationPaths(
        config_dir=dirs.user_config_path,
        data_dir=dirs.user_data_path,
        state_dir=dirs.user_state_path,
        cache_dir=dirs.user_cache_path,
    )


def test_cli_saved_native_precedence_without_rewrite(tmp_path: Path) -> None:
    """Custom config rediscovers saved paths while per-command flags stay temporary."""
    config = tmp_path / "custom"
    config.mkdir()
    text = f'[paths]\ndata_dir = "{tmp_path / "saved"}"\n'
    (config / "audre.toml").write_text(text)
    resolver = PathResolver(cwd=tmp_path)
    selected = resolver.resolve(DirectoryOverrides(config_dir=Path("custom")))
    assert selected.paths.config_dir == config
    assert selected.paths.data_dir == tmp_path / "saved"
    assert selected.paths.state_dir == tmp_path / "state" / "audre"
    changed = resolver.resolve(
        DirectoryOverrides(config_dir=config, data_dir=Path("runtime"), cache_dir=Path("scratch"))
    )
    assert changed.paths.data_dir == tmp_path / "runtime"
    assert changed.paths.cache_dir == tmp_path / "scratch"
    assert (config / "audre.toml").read_text() == text
    assert resolver.resolve(DirectoryOverrides(config_dir=config)) == selected
    assert selected.paths.saved().data_dir == tmp_path / "saved"


def test_independent_setups_and_database_override(tmp_path: Path) -> None:
    """No hidden pointer makes the last selected config become a global setup."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    for config in (first, second):
        config.mkdir()
        (config / "audre.toml").write_text(f'[paths]\ndata_dir = "{config / "data"}"\n')
    resolver = PathResolver()
    one = resolver.resolve(DirectoryOverrides(config_dir=first))
    two = resolver.resolve(DirectoryOverrides(config_dir=second))
    assert one.paths.database_url(one.settings) != two.paths.database_url(two.settings)
    explicit = ApplicationSettings.model_validate({"database": {"url": "sqlite:///explicit.db"}})
    assert one.paths.database_url(explicit) == "sqlite:///explicit.db"
    assert resolver.resolve().paths.config_dir == tmp_path / "config" / "audre"


def test_shell_overrides_return_to_defaults(tmp_path: Path) -> None:
    """An explicit shell-command flag overlays only that command."""
    defaults = DirectoryOverrides(config_dir=tmp_path / "one", data_dir=tmp_path / "data")
    command = DirectoryOverrides(config_dir=tmp_path / "two")
    assert command.inherit(defaults).config_dir == tmp_path / "two"
    assert command.inherit(defaults).data_dir == defaults.data_dir
    assert DirectoryOverrides().inherit(defaults) == defaults


def test_loader_errors_include_file_and_field(tmp_path: Path) -> None:
    """Invalid field values are contextualized without echoing secret inputs."""
    config = tmp_path / "audre.toml"
    config.write_text('[mcp]\nport = "sensitive-input"\n')
    with pytest.raises(ConfigurationError) as caught:
        TomlLoader().load(config, ApplicationSettings)
    assert str(config) in str(caught.value)
    assert "mcp.port" in str(caught.value)
    assert "sensitive-input" not in str(caught.value)
    config.write_text("[mcp\n")
    with pytest.raises(ConfigurationError, match="invalid TOML at line"):
        TomlLoader().load(config, ApplicationSettings)
    config.write_text('[paths]\ndata_dir = "relative"\n')
    with pytest.raises(ConfigurationError, match="data_dir must be absolute"):
        TomlLoader().load(config, ApplicationSettings)


def test_names_identity_and_symlink_escape(tmp_path: Path) -> None:
    """Configured names resolve by convention and cannot alias external files."""
    config = tmp_path / "setup"
    (config / "profiles").mkdir(parents=True)
    profile = config / "profiles" / "default.toml"
    profile.write_text('name = "default"\nplans = ["collect"]\n')
    loader = ConfigurationLoader(config)
    assert loader.profile("default").plans == ["collect"]
    with pytest.raises(ConfigurationError, match="file not found"):
        loader.plan("missing")
    with pytest.raises(ConfigurationError, match="Invalid"):
        loader.profile("../escape")
    profile.write_text('name = "different"\nplans = []\n')
    with pytest.raises(ConfigurationError, match="filename stem"):
        loader.profile("default")
    (config / "profiles" / "outside.toml").symlink_to(tmp_path / "outside.toml")
    with pytest.raises(ConfigurationError, match="escapes"):
        loader.profile("outside")


def test_credentials_precedence_and_shell_isolation(tmp_path: Path) -> None:
    """An alternate dotenv file replaces the default without mutating process state."""
    (tmp_path / ".env").write_text("OPENAI_API_KEY=default-secret\nGOOGLE_API_KEY=default-google\n")
    alternate = tmp_path / "alternate.env"
    alternate.write_text("OPENAI_API_KEY=alternate-secret\nANTHROPIC_API_KEY=alternate-anthropic\n")
    before = dict(os.environ)
    resolver = CredentialResolver()
    first = resolver.resolve(tmp_path, environment={"OPENAI_API_KEY": "environment-secret"})
    assert first.get("OPENAI_API_KEY") == "environment-secret"
    assert first.get("GOOGLE_API_KEY") == "default-google"
    second = resolver.resolve(tmp_path, Path("alternate.env"), cwd=tmp_path, environment={})
    assert second.get("OPENAI_API_KEY") == "alternate-secret"
    assert second.get("GOOGLE_API_KEY") is None
    third = resolver.resolve(tmp_path, environment={})
    assert third.get("OPENAI_API_KEY") == "default-secret"
    assert third.get("ANTHROPIC_API_KEY") is None
    assert "secret" not in repr(third)
    assert dict(os.environ) == before
    assert (
        resolver.resolve(tmp_path, environment={"OPENAI_API_KEY": ""}).get("OPENAI_API_KEY") == ""
    )


def test_credentials_missing_unreadable_and_literal_values(tmp_path: Path) -> None:
    """Only the default missing file is optional; values never expand other commands' secrets."""
    resolver = CredentialResolver()
    assert resolver.resolve(tmp_path, environment={}).get("OPENAI_API_KEY") is None
    with pytest.raises(ConfigurationError, match="not found"):
        resolver.resolve(tmp_path, tmp_path / "missing")
    with pytest.raises(ConfigurationError, match="cannot read"):
        resolver.resolve(tmp_path, tmp_path)
    (tmp_path / ".env").write_text("OPENAI_API_KEY=${OTHER_SECRET}\n")
    values = resolver.resolve(tmp_path, environment={"OTHER_SECRET": "unrelated"})
    assert values.get("OPENAI_API_KEY") == "${OTHER_SECRET}"
    with pytest.raises(ConfigurationError, match="ANTHROPIC_API_KEY"):
        values.require("ANTHROPIC_API_KEY")


def test_run_overrides_do_not_change_profile() -> None:
    """Flags affect exactly one run while preserving independent defaults."""
    profile = Profile(name="default", plans=[])
    effective = RunOverrides(headed=True, pacing="fast").apply(profile)
    assert not effective.headless and effective.pacing == "fast"
    assert effective.execution_mode == "sequential"
    assert profile.headless and profile.pacing == "human"
