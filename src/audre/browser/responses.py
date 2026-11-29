"""Bound transient response reads for source data loaded by normal browser actions."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError, Response

from audre.domain.errors import AudreError, ErrorCategory
from audre.domain.retry import RetryTiming


class ResponseBuffer:
    """Hold only matching response bodies in memory until the owning worker drains them."""

    def __init__(
        self, endpoint: str, check_owner: Callable[[], object], *, max_bytes: int = 16_777_216
    ) -> None:
        if max_bytes <= 0:
            raise ValueError("Response budget must be positive")
        location = urlsplit(endpoint)
        self.endpoint = location.scheme, location.netloc, location.path
        self.check_owner = check_owner
        self.max_bytes = max_bytes
        self._bodies: list[str] = []
        self._size = 0
        self._failure: AudreError | None = None

    def receive(self, response: Response) -> None:
        """Read matching responses without storing request headers, cookies or URLs."""
        self.check_owner()
        location = urlsplit(response.url)
        if (location.scheme, location.netloc, location.path) != self.endpoint:
            return
        if self._failure is not None:
            return
        if failure := self.http_failure(response):
            self._failure = failure
            self.clear()
            return
        try:
            body = response.body()
            if self._size + len(body) > self.max_bytes or len(self._bodies) >= 128:
                self._failure = AudreError("Collection response budget exceeded")
                self.clear()
                return
            self._bodies.append(body.decode("utf-8"))
            self._size += len(body)
        except BrowserError, UnicodeError:
            self._failure = AudreError("Collection response could not be read")
            self.clear()

    def drain(self) -> list[str]:
        """Transfer transient source bodies to the owner; failures never become empty success."""
        self.check_owner()
        if self._failure is not None:
            raise self._failure
        bodies = self._bodies
        self._bodies = []
        self._size = 0
        return bodies

    def clear(self) -> None:
        """Drop retained source content without writing page data to diagnostics or disk."""
        self._bodies.clear()
        self._size = 0

    def reset(self) -> None:
        """Discard an interrupted capture before a verified read is replayed."""
        self.clear()
        self._failure = None

    @staticmethod
    def http_failure(response: Response) -> AudreError | None:
        """Classify failed navigation and collection responses without exposing their URLs."""
        if response.status < 400:
            return None
        return AudreError(
            f"Browser response failed with HTTP {response.status}",
            (
                ErrorCategory.RATE_LIMIT
                if response.status == 429
                else (ErrorCategory.TRANSIENT if response.status >= 500 else ErrorCategory.HARD)
            ),
            RetryTiming.parse(response.headers.get("retry-after")),
        )
