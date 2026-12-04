"""Shared argparse options and invocation defaults for direct and shell commands."""

from __future__ import annotations

from typing import override

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable
from typing import NoReturn, TypedDict

from cmd2 import Cmd, Cmd2ArgumentParser, Completions

from audre.config.paths import DirectoryOverrides
from audre.domain.errors import ConfigurationError


def directory_complete(app: Cmd, text: str, line: str, begidx: int, endidx: int) -> Completions:
    """Complete directory arguments without offering ordinary files."""
    return app.path_complete(text, line, begidx, endidx, path_filter=os.path.isdir)


class CompletionOptions(TypedDict, total=False):
    """Attach cmd2 completion only to parsers that support it."""

    completer: Callable[..., Completions]


class CommandParser(Cmd2ArgumentParser):
    """Return usage errors through the same structured CLI result path."""

    @override
    def error(self, message: str) -> NoReturn:
        """Raise a safe command configuration error instead of partial output."""
        if message.startswith("unrecognized arguments:"):
            message = "Unrecognized arguments; see command help"
        raise ConfigurationError(message)


class CommonOptions:
    """Add consistent per-command path, environment and output flags."""

    @staticmethod
    def add(parser: argparse.ArgumentParser) -> None:
        """Append logically grouped common options to an argparse parser."""
        paths = parser.add_argument_group("installation directories")
        directory_options: CompletionOptions = (
            {"completer": directory_complete} if isinstance(parser, Cmd2ArgumentParser) else {}
        )
        file_options: CompletionOptions = (
            {"completer": Cmd.path_complete} if isinstance(parser, Cmd2ArgumentParser) else {}
        )
        for name in ("config", "data", "state", "cache"):
            paths.add_argument(
                f"--{name}-dir",
                type=Path,
                help=f"Select the complete {name} directory",
                **directory_options,
            )
        runtime = parser.add_argument_group("invocation")
        runtime.add_argument(
            "--env-file", type=Path, help="Read credentials from this file only", **file_options
        )
        runtime.add_argument(
            "--non-interactive", action="store_true", default=None, help="Prohibit prompts"
        )
        runtime.add_argument(
            "--json", action="store_true", default=None, help="Print a JSON result envelope"
        )
        runtime.add_argument(
            "--debug", action="store_true", default=None, help="Enable redacted debug logging"
        )


@dataclass(frozen=True)
class InvocationOptions:
    """Immutable shell defaults with per-command overlays."""

    directories: DirectoryOverrides = DirectoryOverrides()
    env_file: Path | None = None
    non_interactive: bool = False
    machine: bool = False
    debug: bool = False

    @classmethod
    def from_namespace(
        cls, args: argparse.Namespace, defaults: InvocationOptions | None = None
    ) -> InvocationOptions:
        """Overlay explicit flags without changing the saved shell defaults."""
        defaults = defaults or cls()
        return cls(
            directories=DirectoryOverrides(
                config_dir=args.config_dir,
                data_dir=args.data_dir,
                state_dir=args.state_dir,
                cache_dir=args.cache_dir,
            ).inherit(defaults.directories),
            env_file=args.env_file if args.env_file is not None else defaults.env_file,
            non_interactive=(
                args.non_interactive
                if args.non_interactive is not None
                else defaults.non_interactive
            ),
            machine=args.json if args.json is not None else defaults.machine,
            debug=args.debug if args.debug is not None else defaults.debug,
        )
