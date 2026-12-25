"""Content-addressed artifacts with scoped metadata and atomic local publication.

Filesystem bytes are published before the SQL metadata transaction commits. A
rollback can leave unreferenced bytes, but can never expose an incomplete object
through the service. A future garbage collector must retain referenced objects.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol
from uuid import UUID, uuid4, uuid5

from potbot.domain.auth import WorkspaceContext
from potbot.domain.embeddings import ArtifactEmbeddingManifest, NamedEmbeddingReference
from potbot.domain.errors import (
    CapabilityUnavailableError,
    InvalidInputError,
    ScopeDeniedError,
    SourceUnavailableError,
)
from potbot.domain.serialization import content_hash

if TYPE_CHECKING:
    from potbot.persistence.database import Database

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_ARTIFACT_NAMESPACE = UUID("ca6e6652-05d4-5d38-986d-22fb6ef12a41")


class ArtifactIntegrityError(InvalidInputError):
    """Stored bytes, declared identity, or a locator failed validation."""


@dataclass(frozen=True, slots=True)
class PublishedArtifact:
    digest: str
    byte_length: int
    locator: str


@dataclass(frozen=True, slots=True)
class VerifiedArtifactRange:
    data: bytes
    verified_byte_length: int
    read_calls: int


class ArtifactBackend(Protocol):
    name: str

    def publish(self, workspace_id: UUID, data: bytes) -> PublishedArtifact: ...

    def read(self, workspace_id: UUID, artifact: PublishedArtifact) -> bytes: ...


class LocalArtifactBackend:
    """Local immutable objects; path components are opened without symlink traversal."""

    name = "local-v1"
    supports_range_reads = os.name in {"posix", "nt"}
    supports_chunk_uploads = os.name == "posix"

    def __init__(
        self,
        root: Path,
        *,
        max_bytes: int = 64 * 1024 * 1024,
        max_range_bytes: int = 8 * 1024,
        create_root: bool = True,
    ) -> None:
        if type(max_bytes) is not int or max_bytes < 1:
            raise InvalidInputError("Artifact size limit must be a positive integer.")
        if type(max_range_bytes) is not int or not 1 <= max_range_bytes <= 256 * 1024:
            raise InvalidInputError("Artifact range limit must be between 1 and 262144 bytes.")
        if type(create_root) is not bool:
            raise InvalidInputError("Artifact root creation must be an explicit boolean.")
        self.root = Path(root).absolute()
        self.max_bytes = max_bytes
        # Native artifact Cog schemas retain their independent 8 KiB admission
        # cap. The operator workbench explicitly opts into larger bounded pages
        # using the same whole-object verifier, with one scan per returned page.
        self.max_range_bytes = max_range_bytes
        if os.name == "nt":
            from potbot.persistence.windows_artifact_write import ensure_directory

            try:
                ensure_directory(self.root, create=create_root)
            except OSError as error:
                raise ArtifactIntegrityError("Artifact root must be a real directory.") from error
        else:
            if create_root:
                self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.root.is_symlink() or not self.root.is_dir():
                raise ArtifactIntegrityError("Artifact root must be a real directory.")

    @staticmethod
    def locator(workspace_id: UUID, digest: str) -> str:
        if not isinstance(workspace_id, UUID) or not _DIGEST.fullmatch(digest):
            raise ArtifactIntegrityError("Invalid artifact identity.")
        return f"{workspace_id}/sha256/{digest[:2]}/{digest}"

    @contextmanager
    def _directory(self, locator: str, *, create: bool) -> Iterator[tuple[int, str]]:
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parts = locator.split("/")
            for part in parts[:-1]:
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=descriptor)
                        os.fsync(descriptor)
                    except FileExistsError:
                        pass
                child = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor
                )
                os.close(descriptor)
                descriptor = child
            yield descriptor, parts[-1]
        finally:
            os.close(descriptor)

    @contextmanager
    def _read_stream(self, locator: str) -> Iterator[BinaryIO]:
        if os.name == "nt":
            from potbot.persistence.windows_artifact_read import artifact_stream

            with artifact_stream(self.root, self.root / locator) as stream:
                yield stream
            return
        with self._directory(locator, create=False) as (directory, filename):
            descriptor = os.open(
                filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
            )
            with os.fdopen(descriptor, "rb") as stream:
                yield stream

    def publish(self, workspace_id: UUID, data: bytes) -> PublishedArtifact:
        if not isinstance(data, bytes) or len(data) > self.max_bytes:
            raise InvalidInputError("Artifact payload must be bytes within the size limit.")
        digest = hashlib.sha256(data).hexdigest()
        artifact = PublishedArtifact(digest, len(data), self.locator(workspace_id, digest))
        try:
            if os.name == "nt":
                from potbot.persistence.windows_artifact_write import publish_immutable

                publish_immutable(self.root, artifact.locator, data, digest)
                return artifact
            with self._directory(artifact.locator, create=True) as (directory, filename):
                temporary = f".pending-{uuid4().hex}"
                descriptor = os.open(
                    temporary,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=directory,
                )
                try:
                    with os.fdopen(descriptor, "wb") as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
                    try:
                        os.link(
                            temporary,
                            filename,
                            src_dir_fd=directory,
                            dst_dir_fd=directory,
                            follow_symlinks=False,
                        )
                    except FileExistsError:
                        pass  # Verify the existing object below; never overwrite it.
                    os.fsync(directory)
                finally:
                    os.unlink(temporary, dir_fd=directory)
                    os.fsync(directory)
            self.read(workspace_id, artifact)
            return artifact
        except OSError as error:
            raise ArtifactIntegrityError("Artifact could not be published safely.") from error

    def read(self, workspace_id: UUID, artifact: PublishedArtifact) -> bytes:
        expected = self.locator(workspace_id, artifact.digest)
        if (
            artifact.locator != expected
            or type(artifact.byte_length) is not int
            or not 0 <= artifact.byte_length <= self.max_bytes
        ):
            raise ArtifactIntegrityError("Artifact locator or size failed validation.")
        try:
            with self._read_stream(expected) as stream:
                metadata = os.fstat(stream.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != artifact.byte_length:
                    raise ArtifactIntegrityError("Artifact size or file type has changed.")
                data = stream.read(artifact.byte_length + 1)
        except OSError as error:
            raise ArtifactIntegrityError("Artifact could not be read safely.") from error
        if len(data) != artifact.byte_length or hashlib.sha256(data).hexdigest() != artifact.digest:
            raise ArtifactIntegrityError("Artifact content digest does not match.")
        return data

    def read_range(
        self, workspace_id: UUID, artifact: PublishedArtifact, offset: int, length: int
    ) -> VerifiedArtifactRange:
        """Verify the entire immutable object using bounded reads, retain one slice.

        Integrity is checked before returning any data. There is no whole-object
        buffering or unverified early yield. Logical verification bytes are not
        a measurement of physical disk I/O or process peak memory.
        """
        from potbot.tools.artifact_ranges import (
            MAX_ARTIFACT_BYTES,
            READ_BLOCK_BYTES,
        )

        if not self.supports_range_reads:
            raise CapabilityUnavailableError(
                "Local artifact ranges require a qualified POSIX or Windows reader."
            )

        expected = self.locator(workspace_id, artifact.digest)
        if (
            artifact.locator != expected
            or type(artifact.byte_length) is not int
            or not 0 <= artifact.byte_length <= min(self.max_bytes, MAX_ARTIFACT_BYTES)
            or type(offset) is not int
            or not 0 <= offset <= artifact.byte_length
            or type(length) is not int
            or not 1 <= length <= self.max_range_bytes
        ):
            raise InvalidInputError("Artifact range or pinned revision is invalid.")
        captured = bytearray()
        digest, position, calls = hashlib.sha256(), 0, 0
        try:
            with self._read_stream(expected) as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_size != artifact.byte_length:
                    raise ArtifactIntegrityError("Artifact size or file type has changed.")
                while True:
                    block = stream.read(READ_BLOCK_BYTES)
                    calls += 1
                    if not block:
                        break
                    if position + len(block) > artifact.byte_length:
                        raise ArtifactIntegrityError("Artifact grew during verification.")
                    digest.update(block)
                    start, end = (
                        max(offset, position),
                        min(offset + length, position + len(block)),
                    )
                    if start < end:
                        captured.extend(block[start - position : end - position])
                    position += len(block)
                after = os.fstat(stream.fileno())

            def stamp(s: os.stat_result) -> tuple[int, int, int, int, int]:
                return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

            if (
                stamp(before) != stamp(after)
                or position != artifact.byte_length
                or digest.hexdigest() != artifact.digest
            ):
                raise ArtifactIntegrityError("Artifact changed or its full digest does not match.")
        except FileNotFoundError as error:
            raise SourceUnavailableError("Retained artifact bytes are unavailable.") from error
        except OSError as error:
            raise ArtifactIntegrityError(
                "Artifact range is unavailable or cannot be read safely."
            ) from error
        return VerifiedArtifactRange(bytes(captured), position, calls)

    def publish_chunks(
        self,
        workspace_id: UUID,
        chunks: Iterable[bytes],
        *,
        expected_digest: str,
        byte_length: int,
        before_publish: Callable[[], None],
    ) -> PublishedArtifact:
        """Stage bounded chunks and atomically expose only the verified whole object."""
        from potbot.tools.artifact_ranges import MAX_ARTIFACT_BYTES, MAX_RANGE_BYTES

        if not self.supports_chunk_uploads:
            raise CapabilityUnavailableError(
                "Chunk publication requires the POSIX backend profile."
            )
        if (
            type(byte_length) is not int
            or not 0 <= byte_length <= min(self.max_bytes, MAX_ARTIFACT_BYTES)
            or not callable(before_publish)
        ):
            raise InvalidInputError("Chunk publication exceeds its independently pinned bound.")
        artifact = PublishedArtifact(
            expected_digest, byte_length, self.locator(workspace_id, expected_digest)
        )
        digest, written = hashlib.sha256(), 0
        try:
            with self._directory(artifact.locator, create=True) as (directory, filename):
                temporary = f".pending-{uuid4().hex}"
                descriptor = os.open(
                    temporary,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=directory,
                )
                try:
                    with os.fdopen(descriptor, "wb") as stream:
                        for chunk in chunks:
                            if (
                                not isinstance(chunk, bytes)
                                or not 1 <= len(chunk) <= MAX_RANGE_BYTES
                                or written + len(chunk) > byte_length
                            ):
                                raise ArtifactIntegrityError(
                                    "Upload chunk exceeds its bounded source."
                                )
                            if stream.write(chunk) != len(chunk):
                                raise ArtifactIntegrityError(
                                    "Upload chunk was not completely written."
                                )
                            digest.update(chunk)
                            written += len(chunk)
                        stream.flush()
                        os.fsync(stream.fileno())
                    if written != byte_length or digest.hexdigest() != expected_digest:
                        raise ArtifactIntegrityError("Complete upload length or SHA-256 differs.")
                    before_publish()
                    try:
                        os.link(
                            temporary,
                            filename,
                            src_dir_fd=directory,
                            dst_dir_fd=directory,
                            follow_symlinks=False,
                        )
                    except FileExistsError:
                        pass
                    os.fsync(directory)
                finally:
                    os.unlink(temporary, dir_fd=directory)
                    os.fsync(directory)
            # Also check a pre-existing content-addressed destination without buffering it.
            self.read_range(workspace_id, artifact, 0, 1)
            before_publish()
            return artifact
        except OSError as error:
            raise ArtifactIntegrityError("Upload could not be published safely.") from error


class ArtifactStore:
    def __init__(self, db: Database, backend: ArtifactBackend) -> None:
        self.db = db
        self.backend = backend

    def put(
        self, context: WorkspaceContext, data: bytes, media_type: str = "application/octet-stream"
    ) -> dict[str, Any]:
        with self.db.transaction(context) as connection:
            return self.put_in_transaction(connection, context, data, media_type)

    def put_in_transaction(
        self,
        connection: Any,
        context: WorkspaceContext,
        data: bytes,
        media_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        if not isinstance(media_type, str) or not 1 <= len(media_type) <= 255:
            raise InvalidInputError("Artifact media type must be a nonempty string.")
        published = self.backend.publish(context.workspace_id, data)
        return self._register(connection, context, published, media_type)

    def put_chunks_in_transaction(
        self,
        connection: Any,
        context: WorkspaceContext,
        chunks: Iterable[bytes],
        *,
        expected_digest: str,
        byte_length: int,
        media_type: str,
        before_publish: Callable[[], None],
    ) -> dict[str, Any]:
        publisher = getattr(self.backend, "publish_chunks", None)
        if (
            not callable(publisher)
            or getattr(self.backend, "supports_chunk_uploads", False) is not True
        ):
            raise CapabilityUnavailableError("Artifact backend has no qualified chunk publisher.")
        if not isinstance(media_type, str) or not 1 <= len(media_type) <= 255:
            raise InvalidInputError("Artifact media type must be a nonempty string.")
        published = publisher(
            context.workspace_id,
            chunks,
            expected_digest=expected_digest,
            byte_length=byte_length,
            before_publish=before_publish,
        )
        if (
            not isinstance(published, PublishedArtifact)
            or published.digest != expected_digest
            or published.byte_length != byte_length
        ):
            raise ArtifactIntegrityError("Backend publication differs from pinned upload.")
        return self._register(connection, context, published, media_type)

    def _register(
        self,
        connection: Any,
        context: WorkspaceContext,
        published: PublishedArtifact,
        media_type: str,
    ) -> dict[str, Any]:
        identity = uuid5(_ARTIFACT_NAMESPACE, f"{context.workspace_id}:{published.digest}")
        connection.execute(
            """INSERT INTO artifacts
            (workspace_id,id,digest,byte_length,media_type,backend,locator)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (workspace_id,digest) DO NOTHING""",
            (
                context.workspace_id,
                identity,
                published.digest,
                published.byte_length,
                media_type,
                self.backend.name,
                published.locator,
            ),
        )
        row = connection.execute(
            "SELECT * FROM artifacts WHERE workspace_id=%s AND digest=%s",
            (context.workspace_id, published.digest),
        ).fetchone()
        if row is None:
            raise ScopeDeniedError("Resource is unavailable in this workspace.")
        if row["byte_length"] != published.byte_length or row["backend"] != self.backend.name:
            raise ArtifactIntegrityError("Existing artifact metadata conflicts with publication.")
        return dict(row)

    def metadata(self, context: WorkspaceContext, artifact_id: UUID) -> dict[str, Any]:
        with self.db.transaction(context) as connection:
            return self._metadata(connection, context, artifact_id)

    def embedding_manifest(self, context: WorkspaceContext, artifact_id: UUID) -> dict[str, Any]:
        """Describe current source-qualified vectors without changing artifact bytes.

        A name may have several sources and compatible or incompatible spaces.
        Every materialization remains a separate reference; names do not merge
        coordinate spaces, confer authority, or claim a custom projection.
        """
        with self.db.transaction(context) as connection:
            artifact = self._metadata(connection, context, artifact_id)
            rows = connection.execute(
                """SELECT v.id AS vector_id,v.embedding_name,v.source_id,v.space_id,
                          v.content_hash AS source_content_hash,v.usage_origin,
                          s.repository_id,s.source_key,s.content AS source_content,s.metadata,
                          ev.id AS view_id,ev.input_format,
                          p.content_hash AS profile_hash,p.content AS profile_content,
                          p.dimensions,p.metric
                   FROM embedding_vectors v
                   JOIN embedding_sources s
                     ON (s.workspace_id,s.id,s.content_hash)=
                        (v.workspace_id,v.source_id,v.content_hash)
                   JOIN embedding_source_heads h
                     ON (h.workspace_id,h.repository_id,h.source_key,h.source_id)=
                        (s.workspace_id,s.repository_id,s.source_key,s.id)
                   JOIN embedding_views ev
                     ON (ev.workspace_id,ev.embedding_name,ev.space_id)=
                        (v.workspace_id,v.embedding_name,v.space_id)
                   JOIN embedding_spaces p
                     ON (p.workspace_id,p.id)=(v.workspace_id,v.space_id)
                   WHERE s.workspace_id=%s AND s.artifact_id=%s AND h.active
                   ORDER BY v.embedding_name COLLATE "C",s.repository_id,
                            s.source_key COLLATE "C",s.id,p.id,v.id""",
                (context.workspace_id, artifact_id),
            ).fetchall()
            groups: dict[str, list[NamedEmbeddingReference]] = {}
            for row in rows:
                if (
                    content_hash({"text": row["source_content"], "metadata": row["metadata"]})
                    != row["source_content_hash"]
                    or content_hash(row["profile_content"]) != row["profile_hash"]
                ):
                    raise ArtifactIntegrityError("Named embedding provenance failed validation.")
                profile = row["profile_content"]
                if not isinstance(profile, dict) or (
                    profile.get("dimensions") != row["dimensions"]
                    or profile.get("metric") != row["metric"]
                    or profile.get("document_format") != "raw"
                ):
                    raise ArtifactIntegrityError("Named embedding space metadata is inconsistent.")
                generation = profile.get("generation")
                if not isinstance(generation, str) or not generation.strip():
                    raise ArtifactIntegrityError("Named embedding generation is unavailable.")
                reference = NamedEmbeddingReference(
                    embedding_name=row["embedding_name"],
                    view_id=row["view_id"],
                    vector_id=row["vector_id"],
                    source_id=row["source_id"],
                    repository_id=row["repository_id"],
                    source_key=row["source_key"],
                    source_content_hash=row["source_content_hash"],
                    space_id=row["space_id"],
                    profile_hash=row["profile_hash"],
                    encoding_input_hash=hashlib.sha256(
                        row["source_content"].encode("utf-8")
                    ).hexdigest(),
                    input_format=row["input_format"],
                    dimensions=row["dimensions"],
                    metric=row["metric"],
                    generation=generation,
                    usage_origin=row["usage_origin"],
                )
                groups.setdefault(reference.embedding_name, []).append(reference)
            return ArtifactEmbeddingManifest(
                workspace_id=context.workspace_id,
                artifact_id=artifact["id"],
                artifact_digest=artifact["digest"],
                byte_length=artifact["byte_length"],
                media_type=artifact["media_type"],
                named_embeddings={name: tuple(references) for name, references in groups.items()},
            ).to_dict()

    @staticmethod
    def _metadata(connection: Any, context: WorkspaceContext, artifact_id: UUID) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM artifacts WHERE workspace_id=%s AND id=%s",
            (context.workspace_id, artifact_id),
        ).fetchone()
        if row is None:
            raise ScopeDeniedError("Resource is unavailable in this workspace.")
        return dict(row)

    def read(self, context: WorkspaceContext, artifact_id: UUID) -> bytes:
        with self.db.transaction(context) as connection:
            return self.read_in_transaction(connection, context, artifact_id)

    def read_range(
        self,
        context: WorkspaceContext,
        artifact_id: UUID,
        *,
        expected_sha256: str,
        expected_byte_length: int,
        offset: int,
        length: int,
    ) -> VerifiedArtifactRange:
        from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError

        row = self.metadata(context, artifact_id)
        if row["digest"] != expected_sha256 or row["byte_length"] != expected_byte_length:
            raise StateMismatchError("Artifact revision differs from its read lease.")
        reader = getattr(self.backend, "read_range", None)
        if (
            row["backend"] != self.backend.name
            or not callable(reader)
            or getattr(self.backend, "supports_range_reads", False) is not True
        ):
            raise CapabilityUnavailableError(
                "This artifact backend has no qualified bounded range reader."
            )
        result: VerifiedArtifactRange = reader(
            context.workspace_id,
            PublishedArtifact(row["digest"], row["byte_length"], row["locator"]),
            offset,
            length,
        )
        if (
            not isinstance(result, VerifiedArtifactRange)
            or not isinstance(result.data, bytes)
            or len(result.data) != min(length, expected_byte_length - offset)
            or result.verified_byte_length != expected_byte_length
        ):
            raise ArtifactIntegrityError(
                "Artifact backend returned an incomplete or inconsistent range."
            )
        return result

    def read_in_transaction(
        self, connection: Any, context: WorkspaceContext, artifact_id: UUID
    ) -> bytes:
        row = self._metadata(connection, context, artifact_id)
        if row["backend"] != self.backend.name:
            raise ArtifactIntegrityError("Artifact storage backend is not available.")
        return self.backend.read(
            context.workspace_id,
            PublishedArtifact(row["digest"], row["byte_length"], row["locator"]),
        )
