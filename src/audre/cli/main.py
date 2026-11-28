"""Launch cmd2 interactively or dispatch one command without entering its loop."""

from __future__ import annotations

import argparse
import shlex
import sys
from collections.abc import Sequence

from audre import __version__
from audre.cli.options import CommonOptions, InvocationOptions
from audre.cli.shell import AudreShell
from audre.config.paths import PathResolver
from audre.domain.errors import AudreError


class Application:
    """Select direct or interactive presentation without duplicating commands."""

    def run(self, argv: Sequence[str] | None = None) -> int:
        """Dispatch arguments through cmd2 and return a meaningful status."""
        parser = argparse.ArgumentParser(description="AUDRE collection and observation services")
        parser.add_argument("--version", action="version", version=f"AUDRE {__version__}")
        CommonOptions.add(parser)
        parser.add_argument(
            "command", nargs="?", help="Command to execute; use help to list available operations"
        )
        parser.add_argument("arguments", nargs=argparse.REMAINDER)
        args = parser.parse_args(argv)
        defaults = InvocationOptions.from_namespace(args)
        if args.command:
            shell = AudreShell(defaults)
            shell.onecmd_plus_hooks(
                shlex.join([args.command, *args.arguments]), add_to_history=False
            )
            return shell.command_status
        if defaults.non_interactive or not sys.stdin.isatty():
            print("AUDRE shell requires a terminal; supply a direct command", file=sys.stderr)
            return 2
        try:
            setup = PathResolver().resolve(defaults.directories)
            setup.paths.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            history = setup.paths.state_dir / "shell-history.dat"
            if not history.exists():
                history.touch(mode=0o600, exist_ok=False)
            shell = AudreShell(defaults, history_file=str(history))
            return shell.cmdloop()
        except (AudreError, OSError) as exc:
            print(f"Cannot start AUDRE shell: {exc}", file=sys.stderr)
            return 2


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch the console entry point.

    :param argv: Optional argument sequence for embedding and tests.
    :return: Process exit status.
    """
    return Application().run(argv)
