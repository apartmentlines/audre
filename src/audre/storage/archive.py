"""Encode portable table archives with bounded buffers and verified manifests."""

from __future__ import annotations

import hashlib
import gzip
import io
import json
import logging
import tarfile
import zlib
from collections.abc import Callable
from datetime import datetime
from typing import Any, BinaryIO, ClassVar, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Boolean, Integer, JSON, String, Table, select
from sqlalchemy.orm import Session

from audre import __version__
from audre.diagnostics.operation_progress import OperationProgress
from audre.domain.errors import ConfigurationError
from audre.storage.tables import Base, UTCDateTime


class TableManifest(BaseModel):
    """Describe one table's ordered columns and exact serialized content."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    columns: list[str]
    rows: int = Field(ge=0)
    parts: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ArchiveManifest(BaseModel):
    """Identify the schema and scope required to interpret an archive."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    format: Literal["audre-backup"] = "audre-backup"
    version: Literal[1] = 1
    audre_version: str = __version__
    schema_revision: str
    created_at: str
    scope: Literal["data", "full"]
    tables: dict[str, TableManifest]


RowVisitor = Callable[[Table, list[dict[str, Any]]], None]


class TableArchive:
    """Stream gzip-compressed tar members without extracting filesystem paths.

    Buffers use a fixed chunk target and fixed-size database batches; an
    individual row can exceed the chunk target.
    The final manifest authenticates table bytes against accidental corruption.
    """

    CHUNK_BYTES: int = 1024 * 1024
    BATCH_ROWS: int = 200
    MANIFEST_BYTES: int = 1024 * 1024
    DATA_TABLES: frozenset[str] = frozenset(
        {
            "entities",
            "entity_schemas",
            "publications",
            "target_resolutions",
            "targets",
            "target_metrics",
            "feed_tracking",
            "records",
            "record_observations",
            "record_revisions",
        }
    )

    @classmethod
    def tables(cls, full: bool) -> list[Table]:
        """Return a dependency-closed scope in deterministic dependency order."""
        return [
            table for table in Base.metadata.sorted_tables if full or table.name in cls.DATA_TABLES
        ]

    @staticmethod
    def encode(value: object) -> bytes:
        """Preserve Unicode and reject nonportable floating point values."""
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
            "utf-8"
        )

    @staticmethod
    def add(bundle: tarfile.TarFile, name: str, content: bytes) -> None:
        """Write one private regular member with a known length."""
        member = tarfile.TarInfo(name)
        member.size = len(content)
        member.mode = 0o600
        bundle.addfile(member, io.BytesIO(content))
        cast(list[tarfile.TarInfo], getattr(bundle, "members")).clear()

    @classmethod
    def write(
        cls,
        stream: BinaryIO,
        session: Session,
        revision: str,
        *,
        full: bool,
        progress: OperationProgress | None = None,
    ) -> ArchiveManifest:
        """Export all selected tables from the caller's single read snapshot."""
        manifest = ArchiveManifest(
            schema_revision=revision,
            created_at=datetime.now().astimezone().isoformat(),
            scope="full" if full else "data",
            tables={},
        )
        total_rows = 0
        with tarfile.open(fileobj=stream, mode="w|gz") as bundle:
            for table in cls.tables(full):
                digest = hashlib.sha256()
                rows = parts = 0
                buffer = bytearray()
                if progress is not None:
                    progress.report(
                        "exporting tables", f"{total_rows} rows exported; {table.name}: 0 rows"
                    )
                statement = select(table).order_by(*table.primary_key.columns)
                result = session.execute(statement.execution_options(yield_per=cls.BATCH_ROWS))
                try:
                    for row in result:
                        values = [
                            value.isoformat() if isinstance(value, datetime) else value
                            for value in row
                        ]
                        line = cls.encode(values) + b"\n"
                        if buffer and len(buffer) + len(line) > cls.CHUNK_BYTES:
                            cls.add(bundle, f"tables/{table.name}/{parts:08d}.jsonl", bytes(buffer))
                            parts += 1
                            buffer.clear()
                        buffer.extend(line)
                        digest.update(line)
                        rows += 1
                        if progress is not None and rows % cls.BATCH_ROWS == 0:
                            progress.report(
                                "exporting tables",
                                f"{total_rows + rows} rows exported; {table.name}: {rows} rows",
                            )
                    if buffer:
                        cls.add(bundle, f"tables/{table.name}/{parts:08d}.jsonl", bytes(buffer))
                        parts += 1
                finally:
                    result.close()
                manifest.tables[table.name] = TableManifest(
                    columns=list(table.columns.keys()),
                    rows=rows,
                    parts=parts,
                    sha256=digest.hexdigest(),
                )
                logging.getLogger(__name__).debug("Archived %s: %s rows", table.name, rows)
                total_rows += rows
                if progress is not None:
                    progress.report(
                        "exporting tables", f"{total_rows} rows exported; {table.name}: {rows} rows"
                    )
            cls.add(bundle, "manifest.json", cls.encode(manifest.model_dump()))
        return manifest

    @classmethod
    def decode(cls, table: Table, line: bytes) -> dict[str, Any]:
        """Validate scalar types before a destination driver can coerce them."""
        values = json.loads(line)
        if not isinstance(values, list) or len(values) != len(table.columns):
            raise ConfigurationError(f"Invalid archive row in {table.name}")
        result: dict[str, Any] = {}
        for column, value in zip(table.columns, values, strict=True):
            valid = True
            if value is None:
                valid = column.nullable or isinstance(column.type, JSON)
            elif isinstance(column.type, UTCDateTime):
                valid = isinstance(value, str)
                if valid:
                    value = datetime.fromisoformat(value)
                    valid = value.tzinfo is not None and value.utcoffset() is not None
            elif isinstance(column.type, Boolean):
                valid = type(value) is bool
            elif isinstance(column.type, Integer):
                valid = type(value) is int
            elif isinstance(column.type, String):
                valid = isinstance(value, str)
            elif isinstance(column.type, JSON):
                cls.encode(value)
            else:
                raise ConfigurationError(f"Unsupported archive column {table.name}.{column.name}")
            if not valid:
                raise ConfigurationError(f"Invalid archive value for {table.name}.{column.name}")
            result[column.name] = value
        if table.name == "records" and result["parent_id"] == result["id"]:
            raise ConfigurationError("Archive record cannot parent itself")
        return result

    @classmethod
    def read(cls, stream: BinaryIO, visit: RowVisitor | None = None) -> ArchiveManifest:
        """Verify every member, row count and checksum, optionally consuming bounded batches.

        No archive path is ever extracted. Only known table members in dependency
        order, followed by exactly one manifest, are accepted.
        """
        try:
            return cls._read(stream, visit)
        except (
            tarfile.TarError,
            gzip.BadGzipFile,
            zlib.error,
            EOFError,
            UnicodeError,
            ValueError,
            ValidationError,
        ) as exc:
            raise ConfigurationError("Invalid or damaged AUDRE backup archive") from exc

    @classmethod
    def _read(cls, stream: BinaryIO, visit: RowVisitor | None) -> ArchiveManifest:
        """Scan entries once and compare the final manifest with observed content."""
        stream.seek(0)
        tables = cls.tables(True)
        positions = {table.name: index for index, table in enumerate(tables)}
        digests = {table.name: hashlib.sha256() for table in tables}
        counts = {table.name: 0 for table in tables}
        parts = dict(counts)
        position = -1
        manifest: ArchiveManifest | None = None
        with (
            gzip.GzipFile(fileobj=stream, mode="rb") as compressed,
            tarfile.open(fileobj=compressed, mode="r|") as bundle,
        ):
            setattr(bundle, "stream", True)
            for member in bundle:
                if manifest is not None or not member.isfile():
                    raise ConfigurationError("Unexpected archive member")
                content = bundle.extractfile(member)
                if content is None:
                    raise ConfigurationError("Unreadable archive member")
                with content:
                    if member.name == "manifest.json":
                        if member.size > cls.MANIFEST_BYTES:
                            raise ConfigurationError("Archive manifest is too large")
                        manifest = ArchiveManifest.model_validate_json(content.read())
                        continue
                    path = member.name.split("/")
                    if len(path) != 3 or path[0] != "tables" or path[1] not in positions:
                        raise ConfigurationError("Unknown archive member")
                    name = path[1]
                    if positions[name] < position or path[2] != f"{parts[name]:08d}.jsonl":
                        raise ConfigurationError("Archive table parts are out of order")
                    position = positions[name]
                    parts[name] += 1
                    batch: list[dict[str, Any]] = []
                    for line in content:
                        digests[name].update(line)
                        batch.append(cls.decode(tables[position], line))
                        counts[name] += 1
                        if len(batch) >= cls.BATCH_ROWS:
                            if visit:
                                visit(tables[position], batch)
                            batch = []
                    if batch and visit:
                        visit(tables[position], batch)
            while compressed.read(cls.CHUNK_BYTES):
                pass
        if manifest is None:
            raise ConfigurationError("Archive manifest is missing")
        selected = cls.tables(manifest.scope == "full")
        if set(manifest.tables) != {table.name for table in selected}:
            raise ConfigurationError("Archive scope is missing required tables")
        instant = datetime.fromisoformat(manifest.created_at)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ConfigurationError("Archive creation time requires a timezone")
        for table in tables:
            actual = TableManifest(
                columns=list(table.columns.keys()),
                rows=counts[table.name],
                parts=parts[table.name],
                sha256=digests[table.name].hexdigest(),
            )
            expected = manifest.tables.get(table.name)
            if (expected is None and actual.parts) or (expected is not None and actual != expected):
                raise ConfigurationError(f"Archive checksum or metadata mismatch: {table.name}")
        return manifest
