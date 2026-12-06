"""Exercise real process ownership and publication/crash boundaries for pytest."""

from __future__ import annotations

from typing import override

import argparse
import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import URL
from sqlalchemy.orm import Session

from audre.domain.contracts import CollectedRecord, Entity, JsonObject
from audre.plans.temporary import TemporaryWorkspace
from audre.storage.database import Database
from audre.storage.locks import Ownership
from audre.storage.publication import PublicationContext, Publisher
from audre.storage.tables import RecordRow


class CrashingPublisher(Publisher):
    """Exit after an actual record insert, before its encompassing transaction commits."""

    @override
    def _insert(
        self,
        session: Session,
        record: CollectedRecord,
        payload: JsonObject,
        parent: RecordRow | None,
        publication_id: int,
        now: datetime,
    ) -> RecordRow:
        super()._insert(session, record, payload, parent, publication_id, now)
        print("staged", flush=True)
        sys.stdin.readline()
        os._exit(23)


class StorageWorker:
    """Expose controlled boundaries with explicit readiness messages to the parent."""

    def run(self) -> int:
        """Run one isolated process experiment selected by pytest."""
        parser = argparse.ArgumentParser()
        parser.add_argument(
            "action",
            choices=[
                "profile",
                "browser",
                "publication",
                "publish",
                "crash",
                "temporary",
                "collection",
                "cleanup",
            ],
        )
        parser.add_argument("--database", type=Path, required=True)
        parser.add_argument("--resource", type=Path)
        parser.add_argument("--input", type=Path)
        parser.add_argument("--debug", action="store_true")
        args = parser.parse_args()
        logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO)
        database = Database(URL.create("sqlite", database=str(args.database)))
        try:
            if args.action in {"publish", "crash"}:
                values = json.loads(args.input.read_text())
                entity = Entity.model_validate(values["entity"])
                records = [CollectedRecord.model_validate(value) for value in values["records"]]
                context = PublicationContext.model_validate(values["context"])
                publisher = (
                    CrashingPublisher(database) if args.action == "crash" else Publisher(database)
                )
                print("ready", flush=True)
                publisher.publish(records, {entity.name: entity}, context, datetime.now(UTC))
                print("committed", flush=True)
                return 0
            if args.action == "temporary":
                with TemporaryWorkspace(args.resource) as path:
                    (path / "partial.json").write_text("temporary data")
                    print(str(path), flush=True)
                    sys.stdin.readline()
                return 0
            ownership = Ownership(database)
            if args.action in {"collection", "cleanup"}:
                with ownership.collection(cleanup=args.action == "cleanup"):
                    print("ready", flush=True)
                    sys.stdin.readline()
                return 0
            lease = (
                ownership.profile(args.resource)
                if args.action == "profile"
                else (
                    ownership.browser(args.resource)
                    if args.action == "browser"
                    else ownership.publication(["sample"])
                )
            )
            with lease:
                print("ready", flush=True)
                sys.stdin.readline()
            return 0
        finally:
            database.close()


if __name__ == "__main__":
    raise SystemExit(StorageWorker().run())
