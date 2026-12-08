"""Retain and restore a repair's working-tree edits without touching the index."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from typing import Any


class Workspace:
    """Snapshot nonignored files while leaving Git history and staging developer-owned."""

    def __init__(self, repository: Path, directory: Path) -> None:
        self.repository: Path = repository
        self.directory: Path = directory

    def git(self, *arguments: str) -> bytes:
        """Execute a bounded, read-only Git operation."""
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(self.repository), *arguments],
            check=True,
            capture_output=True,
            timeout=30,
        ).stdout

    def paths(self) -> set[str]:
        """List tracked and nonignored untracked paths, excluding the archive directory."""
        paths = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        return {
            os.fsdecode(name)
            for name in paths.split(b"\0")
            if name and "archive" not in Path(os.fsdecode(name)).parts
        }

    def identity(self) -> dict[str, str]:
        """Detect index or history changes without refreshing or rewriting either."""
        return {
            "head": self.git("rev-parse", "HEAD").decode().strip(),
            "index": hashlib.sha256(self.git("ls-files", "--stage", "-z")).hexdigest(),
        }

    def safe_path(self, name: str) -> Path:
        """Reject escaping names and parent symlinks before any restore operation."""
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts:
            raise RuntimeError(f"Unsafe repair path: {name}")
        path = self.repository / relative
        if not path.parent.resolve().is_relative_to(self.repository):
            raise RuntimeError(f"Repair path escapes checkout: {name}")
        if any(parent.is_symlink() for parent in path.parents if parent != self.repository.parent):
            raise RuntimeError(f"Repair changed a parent directory to a symlink: {name}")
        return path

    @staticmethod
    def describe(path: Path) -> dict[str, Any]:
        """Describe files, symlinks and tracked deletions without following symlinks."""
        if path.is_symlink():
            return {"kind": "symlink", "target": os.readlink(path)}
        if not path.exists():
            return {"kind": "missing"}
        if not path.is_file():
            raise RuntimeError(f"Repair snapshots require ordinary files: {path}")
        return {
            "kind": "file",
            "mode": stat.S_IMODE(path.stat().st_mode),
            "digest": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    def capture(self) -> None:
        """Save the exact pre-repair working files, including existing developer edits."""
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        entries: dict[str, Any] = {}
        before = self.directory / "before"
        before.mkdir(mode=0o700)
        for number, name in enumerate(sorted(self.paths())):
            path = self.safe_path(name)
            entry = self.describe(path)
            entry["backup"] = str(number)
            if entry["kind"] == "file":
                shutil.copyfile(path, before / str(number))
            entries[name] = entry
        manifest = {"identity": self.identity(), "entries": entries}
        temporary = self.directory / "snapshot.tmp"
        temporary.write_text(json.dumps(manifest, indent=2) + "\n")
        temporary.replace(self.directory / "snapshot.json")

    def finish(self, *, keep: bool) -> None:
        """Retain repair evidence and restore unsuccessful edits.

        :param keep: Keep validated fixes; otherwise restore the captured working files.
        :raises RuntimeError: If staging/history changed or restoration cannot be safe.
        """
        manifest = json.loads((self.directory / "snapshot.json").read_text())
        if self.identity() != manifest["identity"]:
            raise RuntimeError(
                "Git index or HEAD changed during repair; manual reconciliation required"
            )
        entries: dict[str, Any] = manifest["entries"]
        changed: dict[str, Any] = {}
        after = self.directory / "after"
        after.mkdir(exist_ok=True, mode=0o700)
        for number, name in enumerate(sorted(self.paths() | entries.keys())):
            path = self.safe_path(name)
            current = self.describe(path)
            previous = {
                key: value
                for key, value in entries.get(name, {"kind": "missing"}).items()
                if key != "backup"
            }
            if current == previous:
                continue
            changed[name] = {"before": previous, "after": current, "backup": str(number)}
            if current["kind"] == "file":
                shutil.copyfile(path, after / str(number))
        (self.directory / "changes.json").write_text(json.dumps(changed, indent=2) + "\n")
        (self.directory / "worktree.patch").write_bytes(
            self.git("diff", "--binary", "--", ".", ":(exclude)archive/**")
        )
        if not keep:
            for name in changed:
                path = self.safe_path(name)
                previous = entries.get(name, {"kind": "missing"})
                if path.is_symlink() or path.exists():
                    path.unlink()
                if previous["kind"] == "file":
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(self.directory / "before" / previous["backup"], path)
                    path.chmod(previous["mode"])
                elif previous["kind"] == "symlink":
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.symlink_to(previous["target"])
        (self.directory / "finished").write_text("kept\n" if keep else "restored\n")
