"""Expose the profile supervisor as a module and console command."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
from types import FrameType
from uuid import uuid4

from audre.config.paths import DirectoryOverrides, PathResolver
from audre.storage.locks import FileLease
from audre.supervisor.models import Settings, State
from audre.supervisor.output import Feed, FeedHandler
from audre.supervisor.processes import Cancelled
from audre.supervisor.runner import Supervisor

DEFAULT_CODEX_PROFILE = "audre-repair"


class Application:
    """Parse a new execution or explicitly resume an existing durable queue."""

    @staticmethod
    def parser() -> argparse.ArgumentParser:
        """Keep option inventories in executable help."""
        parser = argparse.ArgumentParser(
            description="Run profiles concurrently with verified targets and bounded Codex repairs"
        )
        parser.add_argument(
            "profiles",
            nargs="*",
            help="Distinct configured profiles; plans and targets run in configured order",
        )
        parser.add_argument(
            "--codex-profile",
            help=f"Codex repair profile (default: {DEFAULT_CODEX_PROFILE})",
        )
        parser.add_argument(
            "--resume",
            type=Path,
            help="Resume saved settings; omit profiles and other execution options",
        )
        parser.add_argument(
            "--directory",
            type=Path,
            help="New evidence directory outside the checkout (default: a unique cache directory)",
        )
        parser.add_argument(
            "--repository", type=Path, help="Editable AUDRE checkout (default: current directory)"
        )
        installation = parser.add_argument_group("Installation")
        for name in ("config-dir", "data-dir", "state-dir", "cache-dir"):
            installation.add_argument(
                f"--{name}", type=Path, help=f"AUDRE {name.replace('-', ' ')} override"
            )
        installation.add_argument(
            "--env-file", type=Path, help="Credentials file forwarded to every AUDRE command"
        )
        recovery = parser.add_argument_group("Supervision")
        recovery.add_argument(
            "--max-attempts",
            type=int,
            help="Maximum target executions including the initial run (default: 3)",
        )
        recovery.add_argument(
            "--retry-delay",
            type=float,
            help="Seconds before retrying a healthy target (default: 600)",
        )
        recovery.add_argument(
            "--progress-interval", type=float, help="Seconds between progress reports (default: 30)"
        )
        recovery.add_argument(
            "--repair-timeout",
            type=float,
            help="Maximum seconds per Codex repair session (default: 3600)",
        )
        parser.add_argument("--debug", action="store_true", help="Enable debug logging")
        return parser

    @staticmethod
    def check_codex() -> None:
        """Require a launchable repair CLI before starting collection.

        :raises RuntimeError: If Codex or its runtime cannot start successfully.
        """
        try:
            subprocess.run(
                ["codex", "--version"],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                "Cannot start Codex CLI. Set PATH to include codex and its runtime "
                + "(node for npm installations), then verify `codex --version` "
                + "in the same environment used to launch audre-supervise. "
                + f"Startup error: {exc}"
            ) from exc

    @staticmethod
    def check_repository(repository: Path) -> None:
        """Require the current interpreter's editable AUDRE checkout before executing work."""
        distribution = importlib.metadata.distribution("audre")
        direct = json.loads(distribution.read_text("direct_url.json") or "{}")
        if (
            not direct.get("dir_info", {}).get("editable")
            or direct.get("url") != repository.as_uri()
        ):
            raise ValueError(
                "AUDRE must be installed editable from --repository in this Python environment"
            )
        root = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repository), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
        if Path(root).resolve() != repository:
            raise ValueError("--repository must be the AUDRE Git checkout root")

    def settings(self, args: argparse.Namespace) -> Settings:
        """Resolve installation paths once and reject duplicate profiles before spawning."""
        if not args.profiles:
            raise ValueError("A new execution requires profiles")
        if len(set(args.profiles)) != len(args.profiles):
            raise ValueError("Duplicate profiles are not allowed")
        paths = (
            PathResolver()
            .resolve(
                DirectoryOverrides(
                    config_dir=args.config_dir,
                    data_dir=args.data_dir,
                    state_dir=args.state_dir,
                    cache_dir=args.cache_dir,
                )
            )
            .paths
        )
        values = {
            name: getattr(args, name)
            for name in ("max_attempts", "retry_delay", "progress_interval", "repair_timeout")
            if getattr(args, name) is not None
        }
        return Settings(
            profiles=args.profiles,
            codex_profile=(
                args.codex_profile if args.codex_profile is not None else DEFAULT_CODEX_PROFILE
            ),
            repository=(args.repository or Path.cwd()).expanduser().resolve(),
            directories={
                name: getattr(paths, name)
                for name in ("config_dir", "data_dir", "state_dir", "cache_dir")
            },
            env_file=args.env_file.expanduser().resolve() if args.env_file else None,
            **values,
        )

    def run(self, argv: Sequence[str] | None = None) -> int:
        """Prepare, lock, supervise, and restore caller signal handlers."""
        parser = self.parser()
        args = parser.parse_args(argv)
        logger = logging.getLogger()
        old_level = logger.level
        console = FeedHandler(debug=args.debug)
        logger.addHandler(console)
        logger.setLevel(logging.DEBUG if args.debug else logging.INFO)
        old_mask = os.umask(0o077)
        handler: logging.FileHandler | None = None
        try:
            if args.resume:
                if args.profiles or any(
                    value is not None
                    for name, value in vars(args).items()
                    if name not in {"profiles", "resume", "debug"}
                ):
                    raise ValueError("--resume uses saved settings; only --debug may accompany it")
                directory = args.resume.expanduser().resolve()
                state = State.model_validate_json((directory / "state.json").read_text())
            else:
                settings = self.settings(args)
                name = f"{datetime.now(UTC):%Y%m%dT%H%M%S}-{uuid4().hex[:8]}"
                directory = (
                    (args.directory or settings.directories["cache_dir"] / "supervisor" / name)
                    .expanduser()
                    .resolve()
                )
                state = State(settings=settings)
            console.set_profiles(state.settings.profiles)
            if directory.is_relative_to(state.settings.repository):
                raise ValueError("Supervisor evidence must be stored outside the source checkout")
            self.check_repository(state.settings.repository)
            if not args.resume:
                directory.mkdir(parents=True, mode=0o700, exist_ok=False)
            handler = logging.FileHandler(directory / "supervisor.log")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logging.getLogger().addHandler(handler)
            self.check_codex()
            Feed.event(
                "READY",
                "Validating saved profiles" if args.resume else "Validating selected profiles",
                details=f"Evidence: {directory}\nTimes: {datetime.now().astimezone():%Z}",
            )
            with (
                FileLease(directory / "supervisor.lock"),
                FileLease(state.settings.repository / ".git" / "audre-supervisor.lock"),
            ):
                supervisor = Supervisor(directory, state)

                def cancel(signum: int, frame: FrameType | None) -> None:
                    """Request orderly child cleanup without launching any more work."""
                    del signum, frame
                    Feed.event(
                        "STOPPING",
                        "Stopping owned processes; waiting for cleanup",
                        level=logging.WARNING,
                    )
                    supervisor.cancellation.set()

                previous = {
                    sig: signal.signal(sig, cancel) for sig in (signal.SIGINT, signal.SIGTERM)
                }
                try:
                    supervisor.prepare(resume=bool(args.resume))
                    return supervisor.run()
                finally:
                    for sig, saved in previous.items():
                        signal.signal(sig, saved)
        except KeyboardInterrupt, Cancelled:
            Feed.event("CANCELLED", "Supervision interrupted", level=logging.WARNING)
            return 130
        except Exception as exc:
            Feed.event("STOPPED", str(exc), level=logging.ERROR, exc_info=True)
            return 2
        finally:
            os.umask(old_mask)
            if handler is not None:
                logger.removeHandler(handler)
                handler.close()
            logger.removeHandler(console)
            console.close()
            logger.setLevel(old_level)


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch the supervisor CLI.

    :param argv: Optional arguments for embedding and tests.
    :return: Zero for complete success, nonzero for failure or interruption.
    """
    return Application().run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
