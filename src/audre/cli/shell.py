"""Dispatch implemented operations through common cmd2 command definitions."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import shlex
from pathlib import Path
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TextIO

from cmd2 import Choices, Cmd, Statement, with_argparser
from cmd2.exceptions import Cmd2ArgparseError

from audre.browser.service import LoginService
from audre.cli.options import CommandParser, CommonOptions, InvocationOptions
from audre.cli.presentation import HumanOutput
from audre.cli.parsers import (
    profile_parser,
    logs_parser,
    status_parser,
    export_parser,
    users_parser,
    mcp_parser,
)
from audre.config.credentials import CredentialResolver, Credentials
from audre.config.initialize import Initializer
from audre.config.paths import DirectoryOverrides, PathResolver, Setup
from audre.config.runtime import RunOverrides
from audre.diagnostics.redaction import LoggingSetup, SecretRedactor
from audre.diagnostics.events import EventWriter
from audre.diagnostics.service import DiagnosticService
from audre.domain.contracts import JsonObject, Outcome
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.queries import DiagnosticQuery
from audre.plans.runner import RunService
from audre.mcp.service import MCPService
from audre.storage.database import Database
from audre.storage.locks import OwnershipUnavailable
from audre.users.service import UserService
from pydantic import ValidationError


def init_parser() -> CommandParser:
    """Describe initialization using the shared argparse grammar."""
    parser = CommandParser(
        description="Create missing starter configuration and migrate the database"
    )
    CommonOptions.add(parser)
    return parser


def login_parser() -> CommandParser:
    """Describe explicit private site login for direct and shell use."""
    parser = CommandParser(description="Save and verify a private browser login")
    parser.add_argument("profile", help="Configured profile name")
    parser.add_argument("site", help="Registered site name (facebook or reddit)")
    CommonOptions.add(parser)
    return parser


class AudreShell(Cmd):
    """Present library results; keep business logic in services."""

    prompt = "audre> "

    def __init__(
        self,
        defaults: InvocationOptions | None = None,
        *,
        cwd: Path | None = None,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        history_file: str = "",
    ) -> None:
        super().__init__(
            stdin=stdin,
            stdout=stdout,
            allow_cli_args=False,
            allow_clipboard=False,
            allow_redirection=False,
            auto_load_commands=False,
            persistent_history_file=history_file,
        )
        self.defaults = defaults or InvocationOptions()
        self.prompt = "audre> "
        self.resolver = PathResolver(cwd=cwd)
        self.command_status = 0
        self.machine_output = self.defaults.machine
        self.redactor = SecretRedactor()
        self.exclude_from_history.append("users")
        LoggingSetup.configure(self.defaults.debug, self.redactor)

    def onecmd(self, statement: Statement | str, *, add_to_history: bool = True) -> bool:
        """Capture command outcomes, including parser errors, for direct callers."""
        self.command_status = 0
        self.machine_output = self.defaults.machine or "--json" in shlex.split(str(statement))
        try:
            return super().onecmd(statement, add_to_history=add_to_history)
        except Cmd2ArgparseError as exc:
            cause = exc.__cause__
            self.command_status = (
                cause.code if isinstance(cause, SystemExit) and isinstance(cause.code, int) else 2
            )
        except OwnershipUnavailable as exc:
            self.command_status = 4
            self.present("ownership_unavailable", {"message": self.redactor.text(str(exc))})
        except AudreError as exc:
            self.command_status = (
                2
                if exc.category == ErrorCategory.CONFIGURATION
                else 130 if exc.category == ErrorCategory.CANCELLATION else 1
            )
            self.present(str(exc.category), {"message": self.redactor.text(str(exc))})
        except KeyboardInterrupt, EOFError:
            self.command_status = 130
            self.present("cancelled", {"message": "Command cancelled"})
        except (OSError, ValueError) as exc:
            self.command_status = 1
            self.present("error", {"message": self.redactor.text(str(exc))})
        except Exception:
            self.command_status = 1
            logging.getLogger(__name__).exception("Command failed")
            self.present("error", {"message": "Command failed; inspect local diagnostics"})
        return False

    def default(self, statement: Statement) -> None:
        """Reject unimplemented or unknown commands with a nonzero status."""
        self.command_status = 2
        self.present("configuration", {"message": f"Unknown command: {statement.command}"})

    @with_argparser(init_parser)
    def do_init(self, args: argparse.Namespace) -> None:
        """Create an installation without overwriting existing files or data."""
        options = InvocationOptions.from_namespace(args, self.defaults)
        self.machine_output = options.machine
        setup = self.resolver.resolve(options.directories)
        credentials = CredentialResolver().resolve(
            setup.paths.config_dir, options.env_file, cwd=self.resolver.cwd
        )
        self.redactor = SecretRedactor(credentials.redaction_values())
        LoggingSetup.configure(options.debug, self.redactor)
        result = Initializer(self.resolver).initialize(options.directories)
        self.present("success", result.model_dump(mode="json"))

    def do_exit(self, statement: Statement) -> bool:
        """Exit the AUDRE shell."""
        return True

    @with_argparser(login_parser)
    def do_login(self, args: argparse.Namespace) -> None:
        """Open private visible login and verify the saved session after headless restart."""
        options = InvocationOptions.from_namespace(args, self.defaults)
        self.machine_output = options.machine
        setup = self.resolver.resolve(options.directories)
        credentials = CredentialResolver().resolve(
            setup.paths.config_dir, options.env_file, cwd=self.resolver.cwd
        )
        self.redactor = SecretRedactor(credentials.redaction_values())
        LoggingSetup.configure(options.debug, self.redactor)
        database = Database(setup.paths.database_url(setup.settings))
        try:
            if not options.non_interactive and self.stdin.isatty():
                self.perror(
                    "Complete login privately in standalone Camoufox, then close its window. "
                    "AUDRE will verify the saved session headlessly after it closes.",
                    apply_style=False,
                )
            outcome = LoginService(setup, EventWriter(database, self.redactor)).run(
                args.profile,
                args.site,
                interactive=not options.non_interactive and self.stdin.isatty(),
            )
        finally:
            database.close()
        self.command_status = 0 if outcome == Outcome.SUCCEEDED else 3
        message = (
            "Login verified and saved, including headless restart."
            if outcome == Outcome.SUCCEEDED
            else "Could not verify the saved login after restart. Browser data was retained."
        )
        self.present(str(outcome), {"message": message, "profile": args.profile, "site": args.site})

    @contextmanager
    def configured(
        self, args: argparse.Namespace
    ) -> Iterator[tuple[InvocationOptions, Setup, Credentials, EventWriter]]:
        """Resolve command-specific paths and credentials and close the private database afterward."""
        options = InvocationOptions.from_namespace(args, self.defaults)
        self.machine_output = options.machine
        setup = self.resolver.resolve(options.directories)
        if not (setup.paths.config_dir / "audre.toml").is_file():
            raise ConfigurationError(
                "Installation is not initialized; run audre init with these directory flags"
            )
        credentials = CredentialResolver().resolve(
            setup.paths.config_dir, options.env_file, cwd=self.resolver.cwd
        )
        self.redactor = SecretRedactor(credentials.redaction_values())
        LoggingSetup.configure(options.debug, self.redactor)
        database = Database(setup.paths.database_url(setup.settings))
        try:
            yield options, setup, credentials, EventWriter(database, self.redactor)
        finally:
            database.close()

    @staticmethod
    def overrides(args: argparse.Namespace) -> RunOverrides:
        """Keep one invocation's visibility, pacing and scheduling choices separate."""
        return RunOverrides(
            headed=args.headed, pacing=args.pacing, execution_mode=args.execution_mode
        )

    @with_argparser(profile_parser)
    def do_validate(self, args: argparse.Namespace) -> None:
        """Validate selected configuration without browser actions or model generation."""
        with self.configured(args) as (_, setup, credentials, writer):
            prepared = RunService(setup, credentials, writer).validate(
                args.profile, self.overrides(args)
            )
            self.present(
                "success",
                {
                    "message": f"Profile {args.profile} is valid. Session and service availability are not tested.",
                    "profile": prepared.profile.model_dump(mode="json"),
                    "plans": [plan.plan.name for plan in prepared.plans],
                },
            )

    @with_argparser(profile_parser)
    def do_run(self, args: argparse.Namespace) -> None:
        """Execute a profile, publish complete plans and retain independent outcomes."""
        with self.configured(args) as (options, setup, credentials, writer):
            result = RunService(setup, credentials, writer).run(
                args.profile,
                self.overrides(args),
                interactive=not options.non_interactive and self.stdin.isatty(),
                notify=lambda message: self.perror(message, apply_style=False),
            )
            outcome = result.run.outcome
            self.command_status = {
                Outcome.SUCCEEDED: 0,
                Outcome.DEFERRED: 3,
                Outcome.CANCELLED: 130,
            }.get(outcome, 1)
            data = result.model_dump(mode="json")
            data["message"] = f"Run {result.run.id.value}: {outcome}"
            self.present(str(outcome), data)
            try:
                DiagnosticService(setup, writer).maintain()
            except Exception:
                logging.getLogger(__name__).warning(
                    "Diagnostic maintenance did not complete; run outcome is unchanged"
                )

    @with_argparser(mcp_parser)
    def do_mcp(self, args: argparse.Namespace) -> None:
        """Serve read-only MCP in the foreground without selecting or running any profile."""
        with self.configured(args) as (_, setup, _, writer):
            service = MCPService(setup, writer.database, no_auth=args.no_auth)
            mode = (
                "LOCAL DEVELOPMENT — authentication disabled" if args.no_auth else "OAuth required"
            )
            self.present(
                "starting",
                {
                    "message": f"MCP: {service.address.resource} ({mode})",
                    "connection_url": service.address.resource,
                    "authentication": "none" if args.no_auth else "oauth",
                },
            )
            self.stdout.flush()
            service.run()

    @staticmethod
    def diagnostic_query(args: argparse.Namespace) -> DiagnosticQuery:
        """Validate timezone-aware filter boundaries without echoing rejected values."""
        try:
            return DiagnosticQuery(
                run_id=args.run,
                entities=args.entity,
                profile=args.profile,
                plan=args.plan,
                site=args.site,
                severity=args.severity,
                category=args.category,
                outcome=args.outcome,
                since=args.since,
                until=args.until,
                page_size=args.limit,
                after_event_id=getattr(args, "after_event", 0),
                cursor=getattr(args, "cursor", None),
            )
        except ValidationError as exc:
            raise ConfigurationError(
                "Invalid diagnostic filters; timestamps need timezones, limit must be 1–500, and since must precede until"
            ) from exc

    @with_argparser(status_parser)
    def do_status(self, args: argparse.Namespace) -> None:
        """Show recent run/attempt outcomes after checking abandoned local ownership."""
        request = self.diagnostic_query(args)
        with self.configured(args) as (_, setup, _, writer):
            service = DiagnosticService(setup, writer)
            service.maintain()
            self.present("success", {"runs": [run for run in service.queries.status(request)]})

    @with_argparser(logs_parser)
    def do_logs(self, args: argparse.Namespace) -> None:
        """Read filtered structured events with stable pagination and warning/error categories."""
        request = self.diagnostic_query(args)
        with self.configured(args) as (_, setup, _, writer):
            service = DiagnosticService(setup, writer)
            service.maintain()
            self.present("success", service.queries.events(request).model_dump(mode="json"))

    @with_argparser(export_parser)
    def do_diagnostics(self, args: argparse.Namespace) -> None:
        """Export one run locally without sending evidence to any external service."""
        with self.configured(args) as (_, setup, _, writer):
            path = DiagnosticService(setup, writer).export(args.run_id)
            self.present("success", {"message": f"Diagnostic bundle: {path}", "path": str(path)})

    def read_password(self, args: argparse.Namespace, options: InvocationOptions) -> str:
        """Read a private password without placing it in command history or arguments."""
        if args.password_stdin:
            if self.stdin.isatty():
                raise ConfigurationError(
                    "--password-stdin requires redirected input; omit it for hidden prompts"
                )
            password = (
                self.stdin.readline(UserService.maximum_password_length + 3)
                .removesuffix("\n")
                .removesuffix("\r")
            )
            if not password:
                raise ConfigurationError("No password was supplied on standard input")
            return password
        if options.non_interactive or not self.stdin.isatty():
            raise ConfigurationError(
                "Password input requires an interactive terminal or --password-stdin"
            )
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Confirm password: "):
            raise ConfigurationError("Passwords do not match")
        return password

    @with_argparser(users_parser)
    def do_users(self, args: argparse.Namespace) -> None:
        """Administer accounts through the library with private input and explicit deletion intent."""
        with self.configured(args) as (options, setup, _, writer):
            users = UserService(writer.database, setup.paths.config_dir)
            operation = args.operation
            if operation == "list":
                self.present(
                    "success", {"users": [user.model_dump(mode="json") for user in users.list()]}
                )
                return
            if operation in {"add", "passwd"}:
                password = self.read_password(args, options)
                if operation == "add":
                    user = users.add(args.username, password)
                    self.present(
                        "success",
                        {
                            "message": f"User {user.username} created with no grants",
                            "user": user.model_dump(mode="json"),
                        },
                    )
                    return
                users.change_password(args.username, password)
            elif operation == "delete":
                if not args.yes:
                    if options.non_interactive or not self.stdin.isatty():
                        raise ConfigurationError(
                            "User deletion requires --yes without an interactive terminal"
                        )
                    username = users.normalize_username(args.username)
                    if username not in {user.username for user in users.list()}:
                        raise ConfigurationError(f"Unknown user: {username}")
                    if self.read_input(
                        f"Delete user {username}? [y/N] ", history=[]
                    ).strip().lower() not in {"y", "yes"}:
                        self.command_status = 130
                        self.present("cancelled", {"message": "Deletion declined"})
                        return
                users.delete(args.username)
            elif operation == "grant":
                users.grant(args.username, args.entity)
            elif operation == "revoke":
                users.revoke(args.username, args.entity)
            self.present("success", {"message": f"User {args.username}: {operation} completed"})

    def completion_names(self, category: str, tokens: dict[str, list[str]]) -> Choices:
        """Resolve completion against per-command directory flags without mutating shell defaults."""
        try:
            changes = {
                name: Path(tokens[name][-1])
                for name in ("config_dir", "data_dir", "state_dir", "cache_dir")
                if tokens.get(name)
            }
            setup = self.resolver.resolve(
                DirectoryOverrides(**changes).inherit(self.defaults.directories)
            )
            if category != "users":
                return Choices.from_values(
                    path.stem for path in (setup.paths.config_dir / category).glob("*.toml")
                )
            if not (setup.paths.config_dir / "audre.toml").is_file():
                return Choices()
            database = Database(setup.paths.database_url(setup.settings))
            try:
                return Choices.from_values(
                    user.username for user in UserService(database, setup.paths.config_dir).list()
                )
            finally:
                database.close()
        except Exception:
            return Choices()

    def present(self, status: str, data: JsonObject) -> None:
        """Print stable machine envelopes or readable command results."""
        if self.machine_output:
            self.poutput(
                json.dumps(
                    {"schema_version": 1, "status": status, "data": data}, ensure_ascii=False
                )
            )
            return
        if any(name in data for name in ("run", "runs", "events", "users")):
            for line in HumanOutput.lines(data):
                self.poutput(line)
            return
        if "message" in data:
            self.poutput(str(data["message"]))
            return
        self.poutput("Initialization complete. Resolved locations:")
        paths = data.get("paths")
        if isinstance(paths, dict):
            for name, path in paths.items():
                self.poutput(f"  {name}: {path}")
        for label in ("created", "preserved", "next_steps"):
            values = data.get(label)
            if isinstance(values, list):
                self.poutput(f"{label.replace('_', ' ').capitalize()}:")
                for value in values:
                    self.poutput(f"  {value}")
