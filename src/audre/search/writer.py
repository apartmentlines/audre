"""Reconcile a private Meilisearch index with current database records and durable intent."""

from __future__ import annotations

import logging
from threading import Event as Cancellation
from time import monotonic, sleep
from collections.abc import Callable

from meilisearch import Client
from meilisearch.errors import MeilisearchApiError
from meilisearch.models.task import TaskInfo
from sqlalchemy import delete, func, select, update

from audre.domain.contracts import Event, JsonObject
from audre.domain.errors import AudreError
from audre.search.backend import SearchBackend, SearchUnavailable
from audre.search.projection import SearchProjection
from audre.search.progress import SearchProgress
from audre.search.state import SearchState
from audre.storage.database import Database
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.tables import RecordRow, SearchIndexRow, SearchRecordRow


class SearchCancelled(Exception):
    """Stop local waiting without cancelling a durable server-side submission."""


class SearchWriter:
    """Submit bounded replacement batches and confirm only successfully completed tasks."""

    PROGRESS_INTERVAL_SECONDS: int = 5

    def __init__(self, database: Database, backend: SearchBackend) -> None:
        self.database: Database = database
        self.backend: SearchBackend = backend
        self.deadline: float = 0.0
        self.progress: SearchProgress | None = None
        self.cancellation: Cancellation | None = None

    def identity(self) -> str:
        """Read the migration-assigned namespace; readers never create an index."""
        with self.database.read() as session:
            state = session.get(SearchIndexRow, 1)
            if state is None:
                raise AudreError("Search schema missing; run audre db status")
            return state.uid

    def check_deadline(self) -> None:
        """Leave recoverable work when the operation's total time allowance is exhausted."""
        if self.cancellation is not None and self.cancellation.is_set():
            raise SearchCancelled
        if monotonic() >= self.deadline:
            raise SearchUnavailable("Indexing unfinished; run audre search sync to continue")
        if self.progress is not None:
            self.progress.report()

    def wait(self, client: Client, task_id: int, stamp: str | None = None) -> str:
        """Poll with backoff, respect cancellation and discard server-provided failure text."""
        delay = 0.05
        reported_at = monotonic()
        while True:
            self.check_deadline()
            try:
                task = client.get_task(task_id)
            except MeilisearchApiError as exc:
                if exc.code == "task_not_found":
                    if self.progress is not None:
                        self.progress.task_id = self.progress.task_status = None
                    return "missing"
                raise
            if stamp is not None and task.enqueued_at.isoformat() != stamp:
                if self.progress is not None:
                    self.progress.task_id = self.progress.task_status = None
                return "missing"
            if task.status in {"succeeded", "failed", "canceled"}:
                if self.progress is not None:
                    self.progress.task_id = self.progress.task_status = None
                return task.status
            if self.progress is not None:
                self.progress.task_id = task_id
                self.progress.task_status = task.status
            elif monotonic() - reported_at >= self.PROGRESS_INTERVAL_SECONDS:
                logging.getLogger(__name__).info(
                    "Search indexing: task %d %s", task_id, task.status
                )
                reported_at = monotonic()
            if self.cancellation is None:
                sleep(delay)
            else:
                self.cancellation.wait(delay)
            delay = min(delay * 2, 1.0)

    def finish(self, client: Client) -> None:
        """Resolve recorded work before submitting newer writes, preserving newer desired values."""
        with self.database.read() as session:
            state = session.get(SearchIndexRow, 1)
            assert state is not None
            task_id, action, submitted, stamp = (
                state.task_id,
                state.action,
                state.submitted,
                state.task_stamp,
            )
        if task_id is None:
            return
        outcome = self.wait(client, task_id, stamp)
        with self.database.transaction() as session:
            state = session.get(SearchIndexRow, 1)
            assert state is not None
            if outcome == "succeeded":
                if action == "clear":
                    session.execute(update(SearchRecordRow).values(confirmed=None, failure=None))
                    session.execute(
                        delete(SearchRecordRow).where(SearchRecordRow.desired.is_(None))
                    )
                for identifier, fingerprint in submitted.items():
                    row = session.get(SearchRecordRow, int(identifier))
                    if row is not None and row.desired == fingerprint:
                        if fingerprint is None:
                            session.delete(row)
                        else:
                            row.confirmed = str(fingerprint)
                            row.failure = None
            elif outcome in {"failed", "canceled"}:
                for identifier in submitted:
                    row = session.get(SearchRecordRow, int(identifier))
                    if row is not None and row.desired == submitted[identifier]:
                        row.failure = "Meilisearch task failed; run audre search sync"
            state.task_id, state.action, state.submitted = None, None, {}
            state.task_stamp = None
        if outcome in {"failed", "canceled"}:
            raise SearchUnavailable("Indexing task failed; run audre search sync")

    def submit(
        self,
        client: Client,
        action: str,
        fingerprints: JsonObject,
        operation: Callable[[], TaskInfo],
    ) -> None:
        """Save task identity immediately; an interrupted submission is reconciled remotely."""
        self.check_deadline()
        task = operation()
        with self.database.transaction() as session:
            state = session.get(SearchIndexRow, 1)
            assert state is not None
            state.task_id, state.action, state.submitted = task.task_uid, action, fingerprints
            state.task_stamp = task.enqueued_at.isoformat()
        self.finish(client)

    def prepare(self, client: Client, uid: str, *, create: bool) -> bool:
        """Drain unrecorded submissions after crashes, then configure writer operations."""
        with self.database.transaction() as session:
            state = session.get(SearchIndexRow, 1)
            assert state is not None
            if state.endpoint != self.backend.address:
                state.endpoint = self.backend.address
                state.task_id, state.action, state.submitted = None, None, {}
                state.task_stamp = None
                session.execute(update(SearchRecordRow).values(confirmed=None, failure=None))
        self.finish(client)
        while True:
            self.check_deadline()
            pending = client.get_tasks(
                {"indexUids": [uid], "statuses": ["enqueued", "processing"], "limit": 100}
            )
            if not pending.results:
                break
            for task in pending.results:
                self.wait(client, task.uid)
        try:
            client.get_index(uid)
        except MeilisearchApiError as exc:
            if exc.code != "index_not_found":
                raise
            if not create:
                return False
            with self.database.transaction() as session:
                session.execute(update(SearchRecordRow).values(confirmed=None))
            self.submit(
                client, "create", {}, lambda: client.create_index(uid, {"primaryKey": "id"})
            )
        if create:
            index = client.index(uid)
            settings = index.get_settings()
            if any(settings.get(key) != value for key, value in SearchProjection.SETTINGS.items()):
                self.submit(
                    client, "settings", {}, lambda: index.update_settings(SearchProjection.SETTINGS)
                )
        return True

    def remote(self, client: Client, uid: str) -> dict[str, str]:
        """Inspect remote identities and fingerprints independently of local acknowledgments."""
        result: dict[str, str] = {}
        offset = 0
        while True:
            self.check_deadline()
            page = client.index(uid).get_documents(
                {"offset": offset, "limit": 500, "fields": ["id", "fingerprint"]}
            )
            for item in page.results:
                value = dict(item)
                result[str(value["id"])] = str(value.get("fingerprint", ""))
            if self.progress is not None:
                self.progress.remote_scanned += len(page.results)
            if offset + len(page.results) >= page.total or not page.results:
                return result
            offset += len(page.results)

    def sync(
        self,
        *,
        seconds: float | None = None,
        notify: Callable[[Event], None] | None = None,
    ) -> JsonObject:
        """Repair changed, missing and orphaned documents without truncating oversized content."""
        with Ownership(self.database).search(self.identity()):
            self.deadline = monotonic() + seconds if seconds is not None else float("inf")
            self.progress = SearchProgress(notify)
            try:
                self.progress.report("preparing")
                result = self.backend.call(self._sync)
                self.progress.report("incomplete" if result["remaining"] else "complete")
                return result
            except BaseException:
                self.progress.report("stopped")
                raise
            finally:
                self.progress = None

    def _sync(self, client: Client) -> JsonObject:
        """Use remote equality as recovery evidence and successful tasks as write confirmation."""
        uid = self.identity()
        self.prepare(client, uid, create=True)
        assert self.progress is not None
        self.progress.report("scanning remote index")
        remote = self.remote(client, uid)
        self.progress.report("indexing records")
        seen: set[str] = set()
        after = 0
        indexed = failed = 0
        oversized_records: list[int] = []
        while True:
            self.check_deadline()
            with self.database.transaction() as session:
                rows = list(
                    session.scalars(
                        select(RecordRow)
                        .where(RecordRow.id > after)
                        .order_by(RecordRow.id)
                        .limit(250)
                    )
                )
                if not rows:
                    break
                SearchState.refresh(session, rows)
                session.flush()
                targets = SearchProjection.targets(session, rows)
                documents = [
                    SearchProjection.document(row, targets.get((row.entity, row.target)))
                    for row in rows
                ]
                after = rows[-1].id
                for document in documents:
                    identifier = str(document["id"])
                    seen.add(identifier)
                    state = session.get(SearchRecordRow, int(identifier))
                    assert state is not None
                    if remote.get(identifier) == document["fingerprint"]:
                        state.confirmed = str(document["fingerprint"])
                        state.failure = None
                    else:
                        state.confirmed = None
            written, oversized = self.write_documents(client, uid, documents, remote)
            indexed += written
            failed += len(oversized)
            oversized_records.extend(oversized)
            self.progress.checked += len(documents)

        orphans = sorted(set(remote) - seen)
        self.progress.report("removing orphaned documents")
        for offset in range(0, len(orphans), 250):
            ids = orphans[offset : offset + 250]
            self.submit(
                client,
                "delete",
                {identifier: None for identifier in ids if identifier.isdecimal()},
                lambda: client.index(uid).delete_documents(ids),
            )
            self.progress.deleted += len(ids)
        with self.database.transaction() as session:
            session.execute(
                delete(SearchRecordRow).where(
                    SearchRecordRow.desired.is_(None),
                    SearchRecordRow.record_id.not_in(select(RecordRow.id)),
                    SearchRecordRow.record_id.not_in([int(value) for value in seen]),
                )
            )
            remaining = (
                session.scalar(
                    select(func.count())
                    .select_from(SearchRecordRow)
                    .where(
                        (SearchRecordRow.confirmed.is_(None))
                        | (SearchRecordRow.confirmed != SearchRecordRow.desired)
                        | (SearchRecordRow.desired.is_(None))
                    )
                )
                or 0
            )
        return {
            "indexed": indexed,
            "deleted": len(orphans),
            "failed": failed,
            "oversized_records": [value for value in oversized_records],
            "remaining": remaining,
            "message": (
                "Synchronization complete"
                if not remaining
                else "Unindexed work remains; inspect audre search status and run audre search sync"
            ),
        }

    def write_documents(
        self, client: Client, uid: str, documents: list[JsonObject], remote: dict[str, str]
    ) -> tuple[int, list[int]]:
        """Split server-rejected payloads without truncating individual records."""
        indexed = 0
        oversized: list[int] = []
        batches = [
            [
                document
                for document in documents
                if remote.get(str(document["id"])) != document["fingerprint"]
            ]
        ]
        while batches:
            batch = batches.pop()
            if not batch:
                continue
            try:
                self.write_batch(client, uid, batch)
            except MeilisearchApiError as exc:
                if exc.status_code != 413 and exc.code != "payload_too_large":
                    raise
                if len(batch) > 1:
                    midpoint = len(batch) // 2
                    batches.extend([batch[midpoint:], batch[:midpoint]])
                    continue
                document = batch[0]
                with self.database.transaction() as session:
                    state = session.get(SearchRecordRow, int(str(document["id"])))
                    assert state is not None
                    if state.desired == document["fingerprint"]:
                        state.failure = (
                            "Server rejected the record as too large; content was not truncated"
                        )
                oversized.append(int(str(document["id"])))
                if self.progress is not None:
                    self.progress.failed += 1
            else:
                indexed += len(batch)
                if self.progress is not None:
                    self.progress.indexed += len(batch)
        return indexed, oversized

    def write_batch(self, client: Client, uid: str, batch: list[JsonObject]) -> None:
        """Send complete UTF-8 documents through the official SDK."""
        payload = SearchProjection.encode(batch)
        self.submit(
            client,
            "upsert",
            {str(item["id"]): item["fingerprint"] for item in batch},
            lambda: client.index(uid).add_documents_json(payload, primary_key="id"),
        )

    def clear(self, *, seconds: float = 30) -> JsonObject:
        """Clear only this database's index, retaining all source content and desired state."""
        with Ownership(self.database).search(self.identity()):
            self.deadline = monotonic() + seconds
            return self.backend.call(self._clear)

    def _clear(self, client: Client) -> JsonObject:
        """Reset confirmations only after a successful clear or verified absence."""
        uid = self.identity()
        if self.prepare(client, uid, create=False):
            self.submit(client, "clear", {}, lambda: client.index(uid).delete_all_documents())
        else:
            with self.database.transaction() as session:
                session.execute(update(SearchRecordRow).values(confirmed=None, failure=None))
        return {"message": "Search index cleared; run audre search sync to rebuild"}

    def pending(self, client: Client) -> JsonObject:
        """Prioritize new durable intent without scanning the remote corpus after each target."""
        uid = self.identity()
        self.prepare(client, uid, create=True)
        indexed = 0
        oversized: list[int] = []
        while True:
            self.check_deadline()
            with self.database.transaction() as session:
                states = list(
                    session.scalars(
                        select(SearchRecordRow)
                        .where(
                            SearchRecordRow.failure.is_(None),
                            (SearchRecordRow.confirmed.is_(None))
                            | (SearchRecordRow.confirmed != SearchRecordRow.desired)
                            | (SearchRecordRow.desired.is_(None)),
                        )
                        .order_by(SearchRecordRow.record_id.desc())
                        .limit(250)
                    )
                )
                if not states:
                    break
                identifiers = [state.record_id for state in states]
                rows = list(session.scalars(select(RecordRow).where(RecordRow.id.in_(identifiers))))
                SearchState.refresh(session, rows)
                targets = SearchProjection.targets(session, rows)
                documents = [
                    SearchProjection.document(row, targets.get((row.entity, row.target)))
                    for row in rows
                ]
                deleted = [str(value) for value in set(identifiers) - {row.id for row in rows}]
            if deleted:
                self.submit(
                    client,
                    "delete",
                    {value: None for value in deleted},
                    lambda: client.index(uid).delete_documents(deleted),
                )
            written, failures = self.write_documents(client, uid, documents, {})
            indexed += written
            oversized.extend(failures)
        return {
            "indexed": indexed,
            "failed": len(oversized),
            "oversized_records": [value for value in oversized],
            "remaining": len(oversized),
        }

    def drain(self, cancellation: Cancellation | None = None) -> JsonObject:
        """Drain durable intent without a total deadline; a busy owner can be retried."""
        with Ownership(self.database).search(self.identity(), timeout=0):
            self.deadline = float("inf")
            self.cancellation = cancellation
            try:
                self.check_deadline()
                result = self.backend.call(self.pending)
                if result["failed"]:
                    logging.getLogger(__name__).warning(
                        "Some records exceed the search payload limit; inspect audre search status"
                    )
                return result
            finally:
                self.cancellation = None

    def after_publication(self) -> None:
        """Drain standalone mutations while keeping search failures outside their outcome."""
        if not self.backend.enabled:
            return
        try:
            self.drain()
        except OwnershipUnavailable:
            logging.getLogger(__name__).info(
                "Search indexing deferred to the active index writer; pending work is retained"
            )
        except SearchUnavailable as exc:
            self.backend.fail(str(exc))
        except Exception:
            self.backend.fail("Search indexing stopped after an unexpected error")
