"""Read scoped committed discussion context without retaining database sessions."""

from __future__ import annotations

from collections.abc import Sequence
import hashlib

from sqlalchemy import select

from audre.domain.contracts import CollectedRecord
from audre.domain.errors import AudreError
from audre.storage.database import Database
from audre.storage.tables import RecordRow


class CollectionHistory:
    """Return detached records for explicitly requested source identities and one target."""

    batch_size: int = 400

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    def lookup(
        self,
        entity: str,
        target: str,
        identities: Sequence[str],
    ) -> dict[str, CollectedRecord]:
        """Read current context in short transactions, never inferring feed coverage.

        :return: Existing records keyed by source identity; absent keys remain absent.
        :raises AudreError: If an indexed identity's retained text disagrees.
        """
        requested = list(dict.fromkeys(identities))
        result: dict[str, CollectedRecord] = {}
        for start in range(0, len(requested), self.batch_size):
            batch = requested[start : start + self.batch_size]
            digests = {hashlib.sha256(value.encode()).hexdigest(): value for value in batch}
            if len(digests) != len(batch):
                raise AudreError("Requested history identity digest collision")
            with self.database.read() as session:
                rows = session.scalars(
                    select(RecordRow).where(
                        RecordRow.entity == entity,
                        RecordRow.target == target,
                        RecordRow.identity_digest.in_(digests),
                    )
                )
                for row in rows:
                    if row.source_identity != digests[row.identity_digest]:
                        raise AudreError("Stored history identity digest collision")
                    result[row.source_identity] = CollectedRecord(
                        entity=row.entity,
                        source_identity=row.source_identity,
                        source_parent_identity=row.source_parent_identity,
                        source_root_identity=row.source_root_identity,
                        parent_unavailable_reason=row.parent_unavailable_reason,
                        parent_verified_at=row.parent_verified_at,
                        target=row.target,
                        source_url=row.source_url,
                        source_posted_at=row.source_posted_at,
                        source_modified_at=row.source_modified_at,
                        retrieved_at=row.retrieved_at,
                        schema_version=row.schema_version,
                        payload=row.payload,
                    )
        return result
