"""Define database capabilities for services that observe storage transactions."""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Protocol

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


class DatabaseSessions(Protocol):
    """Expose the engine and short sessions without importing database composition."""

    engine: Engine

    def read(self) -> AbstractContextManager[Session]:
        """Open a short read transaction."""
        ...

    def transaction(self) -> AbstractContextManager[Session]:
        """Open a short write transaction."""
        ...
