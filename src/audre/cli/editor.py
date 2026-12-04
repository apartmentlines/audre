"""Open user-owned Audre configuration without requiring valid configuration."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

from audre.cli.options import InvocationOptions
from audre.config.paths import PathResolver
from audre.domain.errors import ConfigurationError


class ConfigurationEditor:
    """Resolve a small file catalog independently of database and credential loading."""

    def __init__(self, resolver: PathResolver, options: InvocationOptions) -> None:
        self.resolver: PathResolver = resolver
        self.options: InvocationOptions = options
        self.root: Path = resolver.absolute(
            options.directories.config_dir or resolver.defaults.config_dir
        )

    def files(self) -> dict[str, Path]:
        """Name editable files relative to config; .env denotes the selected credential file."""
        paths = {"audre.toml": self.root / "audre.toml"}
        for category in ("profiles", "plans", "entities"):
            for path in sorted((self.root / category).glob("*.toml")):
                if path.is_file() and path.resolve().is_relative_to(self.root):
                    paths[path.relative_to(self.root).as_posix()] = path
        example = self.root / ".env.example"
        if example.is_file():
            paths[".env.example"] = example
        paths[".env"] = (
            self.resolver.absolute(self.options.env_file)
            if self.options.env_file is not None
            else self.root / ".env"
        )
        return paths

    def target(self, name: str) -> Path:
        """Reject arbitrary paths while allowing an explicitly selected external env file."""
        path = self.files().get(name)
        if path is None:
            raise ConfigurationError("Unknown Audre file; use edit --help or tab completion")
        if name != ".env" or self.options.env_file is None:
            if not path.resolve().is_relative_to(self.root):
                raise ConfigurationError("Editable file escapes the configuration directory")
        if not path.is_file():
            if name != ".env" or not path.parent.is_dir():
                raise ConfigurationError("File is missing; initialize this installation first")
        return path.resolve()

    @staticmethod
    def command(override: str | None = None) -> list[str]:
        """Parse editor arguments without a shell, including commands such as code --wait."""
        value = override or os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if not value:
            value = next((name for name in ("nano", "vi") if shutil.which(name)), None)
        if not value:
            raise ConfigurationError("Set VISUAL or EDITOR, or pass edit --editor COMMAND")
        try:
            command = shlex.split(value)
        except ValueError as exc:
            raise ConfigurationError("Invalid editor command quoting") from exc
        if not command:
            raise ConfigurationError("Editor command is empty")
        command[0] = str(Path(command[0]).expanduser())
        return command

    @staticmethod
    def open(path: Path, command: list[str]) -> int:
        """Create missing credential files privately and return the editor's exit status."""
        if not path.exists():
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
        try:
            return subprocess.run([*command, str(path)], check=False).returncode
        except OSError as exc:
            raise ConfigurationError(f"Cannot start editor: {exc.strerror}") from exc
