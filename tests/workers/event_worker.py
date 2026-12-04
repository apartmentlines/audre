"""Publish synthetic events from independent processes for stream integration tests."""

from __future__ import annotations

from collections.abc import Generator

import argparse

from contextlib import contextmanager
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import sys

from sqlalchemy import URL

from audre.diagnostics.events import EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Event
from audre.storage.database import Database


class EventWorker:
    """Exercise real database serialization without network or browser dependencies."""

    def run(self) -> int:
        """Write a bounded batch selected by the test process."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--database", type=Path, required=True)
        parser.add_argument("--count", type=int, default=4)
        parser.add_argument(
            "--action",
            choices=("batch", "crash-before", "crash-after"),
            default="batch",
            help="Experiment (default: %(default)s)",
        )
        parser.add_argument("--debug", action="store_true")
        args = parser.parse_args()
        logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO)
        database = Database(URL.create("sqlite", database=str(args.database)))
        try:
            writer = EventWriter(database, SecretRedactor())
            if args.action != "batch":
                self.crash(database, writer, after_commit=args.action == "crash-after")
                return 0
            for index in range(args.count):
                writer.append(
                    Event(
                        occurred_at=datetime.now(UTC),
                        severity="info",
                        operation="test.process",
                        message=f"Process event {index}",
                    )
                )
        finally:
            database.close()
        return 0

    @staticmethod
    def crash(database: Database, writer: EventWriter, *, after_commit: bool) -> None:
        """Stop at precise transaction boundaries, leaving OS cleanup to process death."""
        observer = database.observe_transaction
        assert observer is not None

        @contextmanager
        def crash_after_commit() -> Generator[None]:
            registration = observer()
            registration.__enter__()
            try:
                yield
            except BaseException:
                registration.__exit__(*sys.exc_info())
                raise
            print("committed", flush=True)
            sys.stdin.readline()
            os._exit(23)

        if after_commit:
            database.observe_transaction = crash_after_commit
        with database.transaction() as session:
            writer.write(
                session,
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="info",
                    operation="test.crash",
                    message="Pending event",
                ),
            )
            print("written", flush=True)
            sys.stdin.readline()
            if not after_commit:
                os._exit(23)


if __name__ == "__main__":
    raise SystemExit(EventWorker().run())
