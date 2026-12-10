"""Drain durable indexing intent on one explicitly owned thread per collection run."""

from __future__ import annotations

import logging
from threading import Event, Thread

from audre.diagnostics.logging import EventLogging
from audre.domain.interfaces import EventSink
from audre.search.backend import SearchUnavailable
from audre.search.writer import SearchCancelled, SearchWriter
from audre.storage.locks import OwnershipUnavailable


class SearchWorker:
    """Coalesce publication notifications and join all indexing before releasing run resources."""

    def __init__(
        self, writer: SearchWriter, cancellation: Event, sink: EventSink | None = None
    ) -> None:
        self.writer: SearchWriter = writer
        self.cancellation: Event = cancellation
        self.sink: EventSink | None = sink
        self.wakeup: Event = Event()
        self.closing: Event = Event()
        self.thread: Thread | None = None

    def __enter__(self) -> SearchWorker:
        """Recover an existing backlog as soon as the collection run starts."""
        if self.writer.backend.enabled:
            self.thread = Thread(target=self.run, name="audre-search", daemon=False)
            self.thread.start()
            self.notify()
        return self

    def notify(self) -> None:
        """Signal committed work without copying records or waiting for the index writer."""
        self.wakeup.set()

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """Drain on normal exit; cancel on exceptional exit and always join before returning."""
        if exc_type is not None:
            self.cancellation.set()
        self.closing.set()
        self.notify()
        if self.thread is not None:
            while self.thread.is_alive():
                try:
                    self.thread.join(timeout=0.1)
                except KeyboardInterrupt:
                    self.cancellation.set()

    def run(self) -> None:
        """Clear the wake-up before draining so concurrent publications trigger another pass."""
        with EventLogging.bind(self.sink):
            while not self.cancellation.is_set():
                self.wakeup.wait()
                self.wakeup.clear()
                self.drain()
                if self.closing.is_set() and not self.wakeup.is_set():
                    break
            if self.cancellation.is_set():
                logging.getLogger(__name__).info(
                    "Search indexing stopped; unfinished work is retained for the next run or "
                    + "audre search sync"
                )

    def drain(self) -> None:
        """Wait for another writer, but defer real failures until a later notification or run."""
        while not self.cancellation.is_set():
            try:
                result = self.writer.drain(self.cancellation)
                if result["indexed"]:
                    logging.getLogger(__name__).info(
                        "Search indexing: %s records confirmed", result["indexed"]
                    )
                return
            except OwnershipUnavailable:
                self.cancellation.wait(0.25)
            except SearchCancelled:
                return
            except SearchUnavailable as exc:
                self.writer.backend.fail(str(exc))
                return
            except Exception:
                self.writer.backend.fail("Search indexing stopped after an unexpected error")
                return
