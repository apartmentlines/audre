"""Own disposable per-attempt working directories without cross-process resume."""

from __future__ import annotations

import shutil
from pathlib import Path
from uuid import UUID, uuid4

from audre.storage.locks import FileLease, OwnershipUnavailable


class TemporaryWorkspace:
    """Delete attempt material on exit and recognize dead owners using kernel leases."""

    def __init__(self, cache_dir: Path) -> None:
        self.root: Path = cache_dir.resolve() / "attempts"
        self.path: Path = self.root / str(uuid4())
        self.lease: FileLease = FileLease(self.path / "owner.lock")

    def __enter__(self) -> Path:
        """Create fresh private temporary state; never select an earlier attempt."""
        guard = FileLease(self.root / ".cleanup.lock")
        guard.acquire(timeout=5)
        try:
            self.path.mkdir(mode=0o700, parents=True, exist_ok=False)
            self.lease.acquire()
        finally:
            guard.release()
        return self.path

    def __exit__(self, *args: object) -> None:
        """Discard all temporary data regardless of attempt outcome."""
        guard = FileLease(self.root / ".cleanup.lock")
        guard.acquire(timeout=5)
        try:
            self.lease.release()
            shutil.rmtree(self.path)
        finally:
            guard.release()

    @classmethod
    def cleanup_abandoned(cls, cache_dir: Path) -> list[Path]:
        """Remove only recognizable AUDRE attempt directories with no live owner."""
        root = cache_dir.resolve() / "attempts"
        removed: list[Path] = []
        if not root.is_dir():
            return removed
        guard = FileLease(root / ".cleanup.lock")
        guard.acquire(timeout=5)
        try:
            return cls._remove_unowned(root)
        finally:
            guard.release()

    @staticmethod
    def _remove_unowned(root: Path) -> list[Path]:
        """Inspect attempt leases while creation and deletion share the root guard."""
        removed: list[Path] = []
        for path in root.iterdir():
            if path.is_symlink() or not path.is_dir() or not (path / "owner.lock").is_file():
                continue
            try:
                UUID(path.name)
            except ValueError:
                continue
            lease = FileLease(path / "owner.lock")
            try:
                lease.acquire()
            except OwnershipUnavailable:
                continue
            lease.release()
            shutil.rmtree(path)
            removed.append(path)
        return removed
