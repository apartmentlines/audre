"""Dispatch implemented operations through common cmd2 command definitions."""

from __future__ import annotations

from collections.abc import Generator
from typing import override

import argparse
import json
import logging
import shlex
import sys
from pathlib import Path

from contextlib import contextmanager
from typing import TextIO, cast

from cmd2 import Choices, CompletionItem, Cmd, Statement, with_argparser
from cmd2.exceptions import Cmd2ArgparseError
from cmd2.pt_utils import Cmd2History

from audre.browser.service import LoginService
from audre.cli.options import CommandParser, CommonOptions, InvocationOptions
from audre.cli.editor import ConfigurationEditor
from audre.cli.configuration import ConfigurationView
from audre.cli.database_arguments import DatabaseArguments
from audre.cli.completion import CompletionCatalog
from audre.cli.presentation import HumanOutput
from audre.cli.event_output import EventOutput
from audre.cli.log_arguments import LogArguments
from audre.cli.repl_events import ReplLogController
from audre.cli.run_events import RunEventView
from audre.cli.record_arguments import RecordArguments
from audre.cli.data_arguments import DataArguments
from audre.cli.data_output import DataOutput
from audre.cli.diagnostic_arguments import DiagnosticArguments
from audre.cli.search_arguments import SearchArguments
from audre.cli.archive_arguments import ArchiveArguments
from audre.search.service import SearchService
from audre.search.backend import SearchUnavailable
from audre.cli.target_completion import TargetCompleter
from audre.cli.parsers import (
    profile_parser,
    config_parser,
    validate_parser,
    edit_parser,
    history_parser,
    profile_choices,
    site_choices,
    logs_parser,
    status_parser,
    export_parser,
    users_parser,
    mcp_parser,
    web_parser,
)
from audre.config.credentials import CredentialResolver, Credentials
from audre.config.initialize import InitializationResult, Initializer
from audre.config.paths import DirectoryOverrides, PathResolver, Setup
from audre.config.runtime import RunOverrides
from audre.diagnostics.logging import EventLogging, LoggingSetup
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.events import EventWriter
from audre.diagnostics.context import EventContext
from audre.diagnostics.service import DiagnosticService
from audre.diagnostics.cleanup import CleanupPreview, CleanupRequest
from audre.diagnostics.follow import EventFollower
from audre.diagnostics.reader import EventReader
from audre.domain.contracts import Event, JsonObject, Outcome
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.event_queries import StatusQuery
from audre.plans.runner import RunService
from audre.mcp.service import MCPService
from audre.web.service import WebService
from audre.storage.database import Database
from audre.storage.backup import BackupService
from audre.storage.restore import ImportPreview, ImportService
from audre.storage.data import DataService, DataSummary
from audre.storage.locks import OwnershipUnavailable
from audre.storage.schema import DatabaseSchema
from audre.storage.queries import RecordQueries
from audre.users.service import UserService
from pydantic import ValidationError


def init_parser() -> CommandParser:
    """Describe initialization using the shared argparse grammar."""
    parser = CommandParser(
        description="Create starter configuration for a new installation and initialize an empty database"
    )
    CommonOptions.add(parser)
    return parser


def login_parser() -> CommandParser:
    """Describe explicit private site login for direct and shell use."""
    parser = CommandParser(description="Save and verify a private browser login")
    parser.add_argument("profile", choices_provider=profile_choices, help="Configured profile name")
    parser.add_argument("site", choices_provider=site_choices, help="Registered site name")
    CommonOptions.add(parser)
    return parser


class AudreShell(Cmd):
    """Present library results; keep business logic in services."""

    prompt: str = "audre> "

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
            shortcuts={"?": "help"},
        )
        for command in (
            "alias",
            "macro",
            "shortcuts",
            "run_script",
            "run_pyscript",
            "shell",
            "_relative_run_script",
        ):
            setattr(self, f"do_{command}", None)
        self.remove_settable("scripts_add_to_history")
        self.editor: str = ""
        self.settables["editor"].description = "Editor command override; empty uses VISUAL/EDITOR"
        self.defaults: InvocationOptions = defaults or InvocationOptions()
        self.main_session.completer = TargetCompleter(self)
        self.prompt = "audre> "
        self.resolver: PathResolver = PathResolver(cwd=cwd)
        self.command_status: int = 0
        self.machine_output: bool = self.defaults.machine
        self.redactor: SecretRedactor = SecretRedactor()
        self.repl_active: bool = False
        self.log_controller: ReplLogController = ReplLogController(self)
        self.register_preloop_hook(self.enter_repl)
        self.register_postloop_hook(self.leave_repl)
        self.exclude_from_history.append("users")
        LoggingSetup.configure(self.defaults.debug, self.redactor)

    @with_argparser(edit_parser)
    def do_edit(self: Cmd, args: argparse.Namespace) -> None:
        """Edit an Audre user configuration file in the selected editor."""
        cast(AudreShell, self).edit_configuration(args)

    def edit_configuration(self, args: argparse.Namespace) -> None:
        """Open user configuration in the selected editor without loading the installation."""
        options = InvocationOptions.from_namespace(args, self.defaults)
        self.machine_output = options.machine
        if options.non_interactive:
            raise ConfigurationError("edit requires interaction; omit --non-interactive")
        editor = ConfigurationEditor(self.resolver, options)
        path = editor.target(args.file)
        command = editor.command(args.editor or self.editor)
        self.perror(f"Editing {path}", apply_style=False)
        code = editor.open(path, command)
        self.command_status = code if code >= 0 else 128 - code
        self.present(
            "success" if code == 0 else "error",
            {
                "message": (
                    f"Editor closed: {path}"
                    if code == 0
                    else f"Editor exited with status {self.command_status}"
                ),
                "path": str(path),
            },
        )

    @with_argparser(history_parser)
    def do_history(self: Cmd, args: argparse.Namespace) -> None:
        """Show or clear command history; use arrow keys to recall commands."""
        cast(AudreShell, self).show_history(args)

    def show_history(self, args: argparse.Namespace) -> None:
        """Inspect or clear history without editing or executing command files."""
        if args.clear:
            self.history.clear()
            if isinstance(self.main_session.history, Cmd2History):
                self.main_session.history.clear()
            if self.persistent_history_file:
                Path(self.persistent_history_file).unlink(missing_ok=True)
            self.poutput("History cleared.")
            return
        for index, item in enumerate(self.history, 1):
            self.poutput(item.pr(index), apply_style=False)

    def completion_options(self, tokens: dict[str, list[str]]) -> InvocationOptions:
        """Overlay completion flags on shell defaults without parsing configuration."""
        changes = {
            name: Path(tokens[name][-1])
            for name in ("config_dir", "data_dir", "state_dir", "cache_dir")
            if tokens.get(name)
        }
        return InvocationOptions(
            directories=DirectoryOverrides(**changes).inherit(self.defaults.directories),
            env_file=(
                Path(tokens["env_file"][-1]) if tokens.get("env_file") else self.defaults.env_file
            ),
        )

    def edit_choices(self, tokens: dict[str, list[str]]) -> Choices:
        """Complete user file names rather than repository paths."""
        files = ConfigurationEditor(self.resolver, self.completion_options(tokens)).files()
        return Choices(
            items=[CompletionItem(name, display_meta=str(path)) for name, path in files.items()]
        )

    def completion_context(
        self, tokens: dict[str, list[str]]
    ) -> tuple[InvocationOptions, dict[str, list[str]]]:
        """Keep refinement suggestions on the active view's installation and selection."""
        options = self.completion_options(tokens)
        view = self.log_controller.view
        if tokens.get("action") != ["refine"] or view is None:
            return options, tokens
        paths = view.resources.setup.paths
        options = InvocationOptions(
            directories=DirectoryOverrides(
                config_dir=paths.config_dir,
                data_dir=paths.data_dir,
                state_dir=paths.state_dir,
                cache_dir=paths.cache_dir,
            )
        )
        request = view.resources.follower.request
        inherited = {
            key: [str(value) for value in getattr(request, plural)]
            for key, plural in LogArguments.arrays.items()
        }
        inherited["severity"] = [request.severity]
        for key in ("run", "attempt"):
            identifier = getattr(request, f"{key}_id")
            if identifier is not None:
                inherited[key] = [str(identifier)]
        for key in tokens.get("clear_filter", []):
            inherited.pop(key, None)
        return options, inherited | tokens

    def enter_repl(self) -> None:
        """Enable background views only while cmd2 owns its interactive prompt loop."""
        self.repl_active = True

    def leave_repl(self) -> None:
        """Detach any viewer when EOF, exit or shutdown leaves the prompt loop."""
        self.repl_active = False
        self.log_controller.stop()

    def interactive_log_view(self) -> bool:
        """Exclude scripts, pipes and direct commands from background prompt rendering."""
        return (
            self.repl_active
            and self.stdin.isatty()
            and self.stdout.isatty()
            and not self.in_script()
            and not self.in_pyscript()
        )

    @override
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

    @override
    def default(self, statement: Statement) -> None:
        """Reject unimplemented or unknown commands with a nonzero status."""
        self.command_status = 2
        self.present("configuration", {"message": f"Unknown command: {statement.command}"})

    @with_argparser(init_parser)
    def do_init(self, args: argparse.Namespace) -> None:
        """Bootstrap new configuration and empty storage without upgrading an existing schema."""
        options = InvocationOptions.from_namespace(args, self.defaults)
        self.machine_output = options.machine
        setup = self.resolver.resolve(options.directories)
        credentials = CredentialResolver().resolve(
            setup.paths.config_dir, options.env_file, cwd=self.resolver.cwd
        )
        self.redactor = SecretRedactor(
            (
                *credentials.redaction_values(),
                setup.settings.meilisearch.master_key.get_secret_value(),
            )
        )
        LoggingSetup.configure(options.debug, self.redactor)
        result = Initializer(self.resolver).initialize(options.directories)
        self.present("success", result.model_dump(mode="json"))

    @with_argparser(DatabaseArguments.parser)
    def do_db(self, args: argparse.Namespace) -> None:
        """Inspect or explicitly upgrade schema without configuration scaffolding or prompts."""
        with (
            self.configured(args, require_schema=False) as (_, _, _, writer),
            EventLogging.bind(None),
        ):
            schema = DatabaseSchema(writer.database)
            if args.operation == "status":
                status = schema.status()
                self.command_status = 0 if status.state == "current" else 2
                self.present(status.state, status.model_dump(mode="json"))
                migrations = status.pending_migrations
            else:
                update = schema.upgrade()
                current = ", ".join(update.current_revisions)
                message = (
                    f"Database schema upgraded to revision {current}."
                    if update.migrations
                    else f"Database schema is current (revision {current}); no migrations applied."
                )
                self.present("success", update.model_dump(mode="json") | {"message": message})
                migrations = update.migrations
            if not self.machine_output:
                for migration in migrations:
                    self.poutput(f"  {migration.revision}: {migration.description}")

    def do_exit(self, statement: Statement) -> bool:
        """Exit the AUDRE shell."""
        del statement
        self.log_controller.stop()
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
        self.redactor = SecretRedactor(
            (
                *credentials.redaction_values(),
                setup.settings.meilisearch.master_key.get_secret_value(),
            )
        )
        LoggingSetup.configure(options.debug, self.redactor)
        database = Database(setup.paths.database_url(setup.settings))
        try:
            DatabaseSchema(database).require_current()
            if not options.non_interactive and self.stdin.isatty():
                self.perror(
                    "Complete login privately in standalone Camoufox, then close its window. "
                    + "AUDRE will verify the saved session headlessly after it closes.",
                    apply_style=False,
                )
            writer = EventWriter(database, self.redactor, setup.settings.diagnostics.record_level)
            with EventLogging.bind(writer.bind(EventContext(profile=args.profile, site=args.site))):
                outcome = LoginService(setup, writer).run(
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
        self, args: argparse.Namespace, *, require_schema: bool = True
    ) -> Generator[tuple[InvocationOptions, Setup, Credentials, EventWriter]]:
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
        self.redactor = SecretRedactor(
            (
                *credentials.redaction_values(),
                setup.settings.meilisearch.master_key.get_secret_value(),
            )
        )
        LoggingSetup.configure(options.debug, self.redactor)
        database = Database(setup.paths.database_url(setup.settings))
        try:
            if require_schema:
                DatabaseSchema(database).require_current()
            writer = EventWriter(database, self.redactor, setup.settings.diagnostics.record_level)
            with EventLogging.bind(writer):
                yield options, setup, credentials, writer
        finally:
            database.close()

    @staticmethod
    def overrides(args: argparse.Namespace) -> RunOverrides:
        """Keep one invocation's visibility, pacing and scheduling choices separate."""
        return RunOverrides(
            headed=args.headed,
            pacing=args.pacing,
            execution_mode=args.execution_mode,
            plans=args.plan,
            targets=args.target,
        )

    @with_argparser(config_parser)
    def do_config(self, args: argparse.Namespace) -> None:
        """List configuration or inspect an item without opening storage or browsers."""
        options = InvocationOptions.from_namespace(args, self.defaults)
        self.machine_output = options.machine
        root = self.resolver.absolute(
            options.directories.config_dir or self.resolver.defaults.config_dir
        )
        data = ConfigurationView(root).inspect(
            args.group, args.name, exclude_none=not self.machine_output
        )
        if self.machine_output:
            self.present("success", data)
        else:
            self.poutput(ConfigurationView.render(data), soft_wrap=False)

    @with_argparser(validate_parser)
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
            with RunEventView(
                EventReader(writer.database, setup.paths.state_dir),
                sys.stderr,
                self.redactor,
                debug=options.debug,
            ) as view:
                result = RunService(setup, credentials, writer).run(
                    args.profile,
                    self.overrides(args),
                    interactive=not options.non_interactive and self.stdin.isatty(),
                    notify=view.report,
                    on_started=view.started,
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

    @with_argparser(mcp_parser)
    def do_mcp(self, args: argparse.Namespace) -> None:
        """Serve read-only MCP in the foreground without selecting or running any profile."""
        with self.configured(args) as (_, setup, credentials, writer):
            service = MCPService(
                setup, writer.database, no_auth=args.no_auth, credentials=credentials
            )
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
            with EventLogging.bind(None):
                service.run()

    @with_argparser(web_parser)
    def do_web(self, args: argparse.Namespace) -> None:
        """Serve the local read-only web interface independently of profiles and collectors."""
        with self.configured(args) as (_, setup, credentials, writer):
            service = WebService(setup, writer.database, credentials=credentials)

            def starting() -> None:
                """Publish the actual local connection URL only after the socket binds."""
                self.present(
                    "starting",
                    {
                        "message": f"Web: {service.address.origin}/ (local read access)",
                        "connection_url": f"{service.address.origin}/",
                        "authentication": "none",
                    },
                )
                self.stdout.flush()

            service.run(starting)

    @staticmethod
    def status_query(args: argparse.Namespace) -> StatusQuery:
        """Validate timezone-aware filter boundaries without echoing rejected values."""
        try:
            return StatusQuery(
                run_id=args.run,
                attempt_id=args.attempt,
                entities=args.entity,
                profiles=args.profile,
                plans=args.plan,
                sites=args.site,
                outcomes=args.outcome,
                since=args.since,
                until=args.until,
                page_size=args.limit,
            )
        except ValidationError as exc:
            raise ConfigurationError(
                "Invalid diagnostic filters; timestamps need timezones, limit must be 1–500, and since must precede until"
            ) from exc

    @with_argparser(status_parser)
    def do_status(self, args: argparse.Namespace) -> None:
        """Show recent run/attempt outcomes after checking abandoned local ownership."""
        request = self.status_query(args)
        with self.configured(args) as (options, setup, _, writer):
            service = DiagnosticService(setup, writer)
            service.reconcile()
            flags: list[str] = []
            for name in ("config", "data", "state", "cache"):
                path = getattr(options.directories, f"{name}_dir")
                if path is not None:
                    flags.extend([f"--{name}-dir", str(self.resolver.absolute(path))])
            if options.env_file is not None:
                flags.extend(["--env-file", str(self.resolver.absolute(options.env_file))])
            self.present_listing(
                args,
                options,
                {"runs": [run for run in service.queries.status(request)]},
                detailed=bool(request.run_id or request.attempt_id),
                command_suffix=" " + shlex.join(flags) if flags else "",
            )

    @with_argparser(RecordArguments.parser)
    def do_records(self, args: argparse.Namespace) -> None:
        """Read a bounded page of committed values without collecting or changing records."""
        request = RecordArguments.query(args)
        with self.configured(args) as (options, _, _, writer):
            page = RecordQueries(writer.database).query(request)
            self.present_listing(
                args,
                options,
                page.model_dump(mode="json"),
            )

    def present_listing(
        self,
        args: argparse.Namespace,
        options: InvocationOptions,
        data: JsonObject,
        *,
        detailed: bool = False,
        command_suffix: str = "",
    ) -> None:
        """Use a terminal pager for human listings while preserving machine envelopes."""
        if self.machine_output:
            self.present("success", data)
            return
        if "records" in data:
            visible = {key: value for key, value in data.items() if key != "next_cursor"}
            text = json.dumps(visible, ensure_ascii=False, indent=2)
        else:
            text = "\n".join(
                HumanOutput.lines(data, detailed=detailed, command_suffix=command_suffix)
            )
        if args.no_pager or options.non_interactive:
            self.poutput(text, apply_style=False)
        else:
            self.ppaged(text)

    @with_argparser(DataArguments.parser)
    def do_data(self, args: argparse.Namespace) -> None:
        """Inspect stored scopes or clear them after a preview and explicit confirmation."""
        with self.configured(args) as (options, setup, credentials, writer):
            service = DataService(writer.database)
            if args.operation == "list":
                self.present("success", {"data_entities": [dict(item) for item in service.list()]})
                return
            if args.operation == "show":
                self.present(
                    "success",
                    service.inspect(args.entity, args.target).model_dump(mode="json"),
                )
                return

            def confirm(summary: DataSummary) -> bool:
                """Keep previews on stderr so stdout remains one JSON result envelope."""
                for line in DataOutput.summary(summary.model_dump(mode="json")):
                    self.perror(line, apply_style=False)
                self.perror(
                    "Clearing affects all profiles sharing this entity. Run history and configuration are retained.",
                    apply_style=False,
                )
                if args.yes:
                    return True
                if options.non_interactive or not self.stdin.isatty():
                    raise ConfigurationError(
                        "Data clearing requires --yes without an interactive terminal"
                    )
                return self.read_input(
                    "Delete this collected data? [y/N] ", history=[]
                ).strip().lower() in {"y", "yes"}

            removed = service.clear(args.entity, args.target, confirm)
            if removed is None:
                self.command_status = 130
                self.present("cancelled", {"message": "Deletion declined"})
            else:
                SearchService(setup, writer.database, credentials).writer.after_publication()
                self.present(
                    "success",
                    {
                        "message": "Collected data cleared",
                        "cleared_data": removed.model_dump(mode="json"),
                    },
                )

    @with_argparser(SearchArguments.parser)
    def do_search(self, args: argparse.Namespace) -> None:
        """Maintain the optional search index through the same grammar in CLI and REPL."""
        data: JsonObject
        with self.configured(args) as (options, setup, credentials, writer):
            service = SearchService(setup, writer.database, credentials)
            if args.operation == "clear" and not args.yes:
                if options.non_interactive or not self.stdin.isatty():
                    raise ConfigurationError(
                        "Search clearing requires --yes without an interactive terminal"
                    )
                if self.read_input(
                    "Clear this installation's search index? [y/N] ", history=[]
                ).strip().lower() not in {"y", "yes"}:
                    self.command_status = 130
                    self.present("cancelled", {"message": "Index clearing declined"})
                    return
            try:
                if args.operation == "status":
                    data = service.status()
                    self.command_status = 0 if data["availability"] == "available" else 1
                elif args.operation == "sync":
                    data = service.writer.sync(notify=self.search_progress)
                    self.command_status = 1 if data["remaining"] else 0
                else:
                    data = service.writer.clear()
            except SearchUnavailable as exc:
                self.command_status = 1
                data = {"message": str(exc)}
            if self.machine_output:
                self.present("success" if self.command_status == 0 else "unavailable", data)
            else:
                self.poutput(json.dumps(data, ensure_ascii=False, indent=2), apply_style=False)

    def search_progress(self, event: Event) -> None:
        """Flush foreground sync activity without contaminating the JSON result envelope."""
        message = self.redactor.text(event.message)
        if self.machine_output:
            print(message, file=sys.stderr, flush=True)
        else:
            self.poutput(message, apply_style=False)
            self.stdout.flush()

    @with_argparser(logs_parser)
    def do_logs(self, args: argparse.Namespace) -> None:
        """Read bounded history, follow commits, or manage the active REPL log view."""
        options = InvocationOptions.from_namespace(args, self.defaults)
        if args.action in {"stop", "refine"}:
            self.control_logs(args, options)
            return
        request = LogArguments.query(args, options)
        with self.configured(args) as (_, setup, _, writer):
            if request.follow and not options.machine and self.interactive_log_view():
                self.log_controller.replace(setup, self.redactor, request)
                self.perror(
                    "Following logs above the prompt. Use logs refine, logs stop, or another logs --follow to replace this view."
                )
                return
            follower = EventFollower(
                EventReader(writer.database, setup.paths.state_dir),
                request,
                reconcile=DiagnosticService(setup, writer).reconcile if request.follow else None,
            )
            output = EventOutput(
                self.stdout,
                sys.stderr,
                machine=options.machine,
                debug=request.severity == "debug",
                redactor=self.redactor,
            )
            self.command_status = output.run(follower)

    def control_logs(self, args: argparse.Namespace, options: InvocationOptions) -> None:
        """Control only the current interactive viewer, never its observed run."""
        if not self.interactive_log_view() or options.machine:
            raise ConfigurationError(
                "logs stop/refine requires the interactive human-readable REPL"
            )
        updates, clear = LogArguments.refinement(args)
        if args.action == "stop":
            if updates or clear:
                raise ConfigurationError("logs stop does not accept selection filters")
            position = self.log_controller.stop()
            self.perror("Log view stopped." if position is not None else "No active log view.")
            if position is not None:
                self.perror(EventOutput.resume_hint(position))
        else:
            try:
                self.log_controller.refine(updates, clear)
            except ValidationError as exc:
                raise ConfigurationError("Invalid log refinement filters") from exc
            self.perror("Log filters updated; continuing after the last completed scan.")

    @with_argparser(ArchiveArguments.backup)
    def do_backup(self, args: argparse.Namespace) -> None:
        """Create a consistent portable archive without recording events into its source."""
        with self.configured(args) as (_, _, _, writer), EventLogging.bind(None):
            path = BackupService.output_path(args.output, self.resolver.cwd)
            manifest = BackupService(writer.database).create(
                path, full=args.full, force=args.force, notify=self.maintenance_progress
            )
            counts = {name: table.rows for name, table in manifest.tables.items()}
            self.present(
                "success",
                {
                    "message": f"Backup created: {path} ({path.stat().st_size} bytes; {sum(counts.values())} rows)",
                    "path": str(path),
                    "bytes": path.stat().st_size,
                    "scope": manifest.scope,
                    "counts": dict(counts),
                },
            )

    @with_argparser(ArchiveArguments.restore)
    def do_import(self, args: argparse.Namespace) -> None:
        """Validate and confirm before restoring; distinguish search recovery from data commit."""
        with (
            self.configured(args, require_schema=False) as (options, setup, credentials, writer),
            EventLogging.bind(None),
        ):
            path = self.resolver.absolute(args.archive)

            def confirm(preview: ImportPreview) -> bool:
                """Show the exact destination and counts even for explicitly confirmed scripts."""
                self.perror(ArchiveArguments.preview(preview), apply_style=False)
                if args.force or (args.yes and not preview.existing.populated):
                    return True
                if options.non_interactive or not self.stdin.isatty():
                    raise ConfigurationError(
                        "Replacing existing data requires --force without an interactive terminal"
                        if preview.existing.populated
                        else "Import requires --yes or --force without an interactive terminal"
                    )
                return self.read_input(
                    (
                        "Delete ALL existing destination data and import this archive? [y/N] "
                        if preview.existing.populated
                        else "Import this archive? [y/N] "
                    ),
                    history=[],
                ).strip().lower() in {"y", "yes"}

            manifest = ImportService(writer.database).execute(path, confirm)
            if manifest is None:
                self.command_status = 130
                self.present("cancelled", {"message": "Import declined"})
                return
            search: JsonObject = {"status": "disabled"}
            message = "Database import completed"
            if setup.settings.meilisearch.enabled:
                self.perror("Database import committed; rebuilding search.", apply_style=False)
                try:
                    result = SearchService(setup, writer.database, credentials).writer.sync()
                    search = {"status": "complete", "result": result}
                    if result.get("remaining"):
                        search["status"] = "pending"
                except (Exception, KeyboardInterrupt) as exc:
                    search = {"status": "pending"}
                    logging.getLogger(__name__).debug(
                        "Search rebuild deferred: %s", type(exc).__name__
                    )
                if search["status"] == "pending":
                    self.command_status = 1
                    message += "; search rebuild incomplete. Run audre search sync"
            self.present(
                "success" if self.command_status == 0 else "search_pending",
                {
                    "message": message,
                    "path": str(path),
                    "imported": True,
                    "scope": manifest.scope,
                    "counts": {name: table.rows for name, table in manifest.tables.items()},
                    "search": search,
                },
            )

    @with_argparser(export_parser)
    def do_diagnostics(self, args: argparse.Namespace) -> None:
        """Export evidence or preview and confirm retention under exclusive maintenance ownership."""
        with self.configured(args) as (options, setup, _, writer):
            service = DiagnosticService(setup, writer)
            if args.action == "export":
                path = service.export(args.run_id)
                self.present(
                    "success", {"message": f"Diagnostic bundle: {path}", "path": str(path)}
                )
                return
            request = CleanupRequest(
                keep_events=args.keep_events,
                keep_summaries=args.keep_summaries,
                keep_artifacts=args.keep_artifacts,
                keep_run=args.keep_run,
                include_exports=args.include_exports,
            )

            def confirm(preview: CleanupPreview) -> bool:
                """Keep confirmation outside database transactions and stdout JSON envelopes."""
                for line in DiagnosticArguments.summary(preview):
                    self.perror(line, apply_style=False)
                if args.yes:
                    return True
                if options.non_interactive or not self.stdin.isatty():
                    raise ConfigurationError(
                        "Diagnostic cleanup requires --yes without an interactive terminal"
                    )
                return self.read_input(
                    "Delete these diagnostics? [y/N] ", history=[]
                ).strip().lower() in {"y", "yes"}

            result = service.cleanup.execute(
                request, confirm, dry_run=args.dry_run, notify=self.maintenance_progress
            )
            if result is None:
                self.command_status = 130
                self.present("cancelled", {"message": "Diagnostic cleanup declined"})
                return
            if not options.machine:
                lines = (
                    DiagnosticArguments.summary(result)
                    if args.dry_run
                    else DiagnosticArguments.completed(result)
                )
                for line in lines:
                    self.poutput(line, apply_style=False)
            failed = result.compaction is not None and result.compaction.error is not None
            if failed:
                self.command_status = 1
            self.present(
                "error" if failed else "success",
                {
                    "message": (
                        "Diagnostics deleted; SQLite compaction failed"
                        if failed
                        else (
                            "Diagnostic cleanup preview"
                            if args.dry_run
                            else "Diagnostic cleanup completed"
                        )
                    ),
                    "dry_run": args.dry_run,
                    "cleanup": result.model_dump(mode="json"),
                },
            )

    def maintenance_progress(self, message: str) -> None:
        """Flush maintenance counts immediately without contaminating JSON stdout."""
        print(self.redactor.text(message), file=sys.stderr, flush=True)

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
        password = self.read_secret("Password: ")
        if password != self.read_secret("Confirm password: "):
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

    def completion_names(
        self, category: str, tokens: dict[str, list[str]], *, historical: bool = False
    ) -> Choices:
        """Suggest configuration and history from the invocation's selected installation."""
        try:
            options, selection = self.completion_context(tokens)
            return CompletionCatalog(self.resolver, options).choices(
                category, selection, historical=historical
            )
        except Exception:
            return Choices()

    def present(
        self, status: str, data: JsonObject, *, detailed: bool = False, command_suffix: str = ""
    ) -> None:
        """Print stable machine envelopes or readable command results."""
        if self.machine_output:
            self.poutput(
                json.dumps(
                    {"schema_version": 1, "status": status, "data": data}, ensure_ascii=False
                )
            )
            return
        if any(name in data for name in ("data_entities", "data_summary", "cleared_data")):
            for line in DataOutput.lines(data):
                self.poutput(line, apply_style=False)
            return
        if "records" in data:
            self.poutput(json.dumps(data, ensure_ascii=False, indent=2), apply_style=False)
            return
        if any(name in data for name in ("run", "runs", "events", "users")):
            for line in HumanOutput.lines(data, detailed=detailed, command_suffix=command_suffix):
                self.poutput(line, apply_style=False)
            return
        if "message" in data:
            self.poutput(str(data["message"]))
            return
        self._present_initialization(InitializationResult.model_validate(data))

    def _present_initialization(self, result: InitializationResult) -> None:
        """Describe configuration creation and database migration as independent outcomes."""
        update = result.database_update
        if update is None:
            raise ValueError("Initialization result is missing its database outcome")
        current = ", ".join(update.current_revisions)
        if not result.created and not update.migrations:
            self.poutput("Nothing to do. Configuration and database schema are up to date.")
        if result.created:
            noun = "file" if len(result.created) == 1 else "files"
            self.poutput(f"Created {len(result.created)} missing configuration {noun}:")
            for path in result.created:
                self.poutput(f"  {path}")
        else:
            self.poutput("Configuration: no files needed to be created.")
        if result.preserved:
            self.poutput(f"Preserved {len(result.preserved)} existing configuration files.")
        if not update.previous_revisions:
            self.poutput(f"Database initialized at schema revision {current}.")
        else:
            self.poutput(
                f"Database schema already up to date (revision {current}); no migrations applied."
            )
        if update.migrations:
            self.poutput("Applied database migrations:")
            for migration in update.migrations:
                self.poutput(f"  {migration.revision}: {migration.description}")
        self.poutput("Resolved locations:")
        for name, path in result.paths.items():
            self.poutput(f"  {name}: {path}")
        if result.next_steps:
            self.poutput("Next steps:")
            for step in result.next_steps:
                self.poutput(f"  {step}")
