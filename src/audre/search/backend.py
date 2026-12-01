"""Isolate the synchronous official SDK behind bounded, secret-safe availability checks."""

from __future__ import annotations

import logging
from collections.abc import Callable
from threading import RLock
from time import monotonic

from meilisearch import Client
from meilisearch.errors import MeilisearchError

from audre.config.credentials import Credentials
from audre.config.settings import MeilisearchSettings


class SearchUnavailable(Exception):
    """Report a fixed safe message instead of SDK errors containing transport credentials."""


class SearchBackend:
    """Serialize SDK access and retry optional service failures after a short cooldown."""

    def __init__(
        self,
        settings: MeilisearchSettings,
        credentials: Credentials,
        *,
        client: Client | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.enabled = settings.enabled
        self.address = settings.http_address
        key = credentials.get("MEILI_MASTER_KEY")
        if key is None:
            key = settings.master_key.get_secret_value()
        self._client = client or Client(settings.http_address, key or None, timeout=2)
        self._clock = clock
        self._retry_at = 0.0
        self._checked_until = 0.0
        self._lock = RLock()

    def fail(self) -> None:
        """Deduplicate actionable warnings without logging external exception text."""
        now = self._clock()
        if now >= self._retry_at:
            logging.getLogger(__name__).warning(
                "Meilisearch unavailable or indexing unfinished; collection is unaffected. "
                "Check search configuration and run audre search sync."
            )
            self._retry_at = now + 10
        self._checked_until = 0

    def call[T](self, operation: Callable[[Client], T]) -> T:
        """Check authenticated access, catch SDK errors and never expose their text."""
        with self._lock:
            if not self.enabled:
                raise SearchUnavailable("Search integration is disabled")
            if self._clock() < self._retry_at:
                raise SearchUnavailable("Search temporarily unavailable; retry after cooldown")
            try:
                if self._clock() >= self._checked_until:
                    self._client.get_version()
                    self._checked_until = self._clock() + 10
                return operation(self._client)
            except MeilisearchError:
                self.fail()
                raise SearchUnavailable(
                    "Search unavailable; check the address/key and run audre search sync"
                ) from None

    def available(self) -> bool:
        """Probe authenticated access without making an optional dependency fatal."""
        try:
            self.call(lambda client: None)
            return True
        except SearchUnavailable:
            return False
