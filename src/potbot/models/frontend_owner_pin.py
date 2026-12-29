"""Epoch-signed proof of the actual supervisor-owned loopback desktop frontend.

This only permits ignoring one authenticated non-model listener in the local
native placement observation. It never proves model availability, exempts an
Ollama owner, grants tools, or accepts a caller-provided PID/endpoint.
"""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from potbot.domain.errors import DomainError, InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.evaluation.publisher_resident_guard import Listener
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.owner_bound_transport import _digest, _process
from potbot.models.owner_pin_registry import _directory, _document, _hex

_DIR = "POTBOT_FRONTEND_OWNER_DIRECTORY"
_LEASE = "POTBOT_FRONTEND_OWNER_LEASE"
_PARENT = "POTBOT_FRONTEND_OWNER_SUPERVISOR"
_PUBLIC = "POTBOT_FRONTEND_OWNER_PUBLIC"
_PRIVATE = "POTBOT_FRONTEND_OWNER_KEY_SECRET"
ENV_NAMES = (_DIR, _LEASE, _PARENT, _PUBLIC, _PRIVATE)
_PORT = 3100
_SCHEMA = "potbot.home-frontend-owner/1"
_MAX_CHAIN = 4


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise InvalidInputError(message)


def _birth(pid: int) -> dict[str, Any]:
    _require(type(pid) is int and pid > 0, "Invalid frontend owner PID")
    with _process(pid) as (birth, image, alive):
        digest = _digest(image)
        _require(alive(), "Frontend owner exited")
        return {"pid": pid, "creation_ticks": birth, "binary": str(image), "binary_sha256": digest}


def _validate_identity(record: object) -> dict[str, Any]:
    _require(
        type(record) is dict
        and set(record) == {"pid", "creation_ticks", "binary", "binary_sha256"},
        "Invalid frontend process identity",
    )
    assert isinstance(record, dict)
    _require(
        type(record["pid"]) is int
        and record["pid"] > 0
        and type(record["creation_ticks"]) is int
        and record["creation_ticks"] > 0
        and type(record["binary"]) is str
        and Path(record["binary"]).is_absolute(),
        "Invalid frontend process identity values",
    )
    _hex(record["binary_sha256"])
    _require(_birth(record["pid"]) == record, "Frontend owner incarnation changed")
    return record


def _parent(pid: int) -> int:
    import psutil  # type: ignore[import-untyped]

    try:
        return int(psutil.Process(pid).ppid())
    except psutil.Error as error:
        raise InvalidInputError("Frontend process parent is unavailable") from error


def _listeners() -> tuple[Listener, ...]:
    import psutil

    try:
        return tuple(
            Listener(con.laddr.ip, con.laddr.port, con.pid)
            for con in psutil.net_connections(kind="inet")
            if con.status == psutil.CONN_LISTEN and con.laddr and con.laddr.port == _PORT
        )
    except psutil.Error as error:
        raise InvalidInputError("Frontend listener observation unavailable") from error


def _lease_alive(generation: str) -> None:
    from potbot.instance import _busy, _Gate, _home, _receipt, _root

    home = _home(None)
    with _Gate(home):
        _require(_busy(home, "service"), "Frontend supervisor lease is no longer held")
        receipt = _receipt(home, "service")
        _require(
            receipt["generation"] == generation and Path(receipt["root"]) == _root(None),
            "Frontend supervisor lease changed",
        )


def _generation(value: str) -> str:
    _require(bool(re.fullmatch(r"[a-f0-9]{32}", value)), "Invalid service lease generation")
    return value


def _signed_body(root: Path, body: dict[str, Any], private: str) -> None:
    _directory(str(root))
    raw = canonical_json(body).encode()
    signature = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private)).sign(raw).hex()
    document = canonical_json({"body": body, "signature": signature}).encode()
    final = root / "frontend.json"
    temp = root / (".frontend-" + secrets.token_hex(16))
    try:
        with temp.open("xb") as stream:
            stream.write(document)
            stream.flush()
            os.fsync(stream.fileno())
        _require(not final.is_symlink() and not final.is_junction(), "Linked frontend proof")
        os.replace(temp, final)
    finally:
        temp.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class FrontendPublication:
    directory: Path
    generation: str
    supervisor: dict[str, Any]
    public: str
    private: str = field(repr=False)

    @classmethod
    def create(cls, root: Path, generation: str) -> FrontendPublication:
        _generation(generation)
        _directory(str(root))
        directory = root / secrets.token_hex(32)
        directory.mkdir(mode=0o700)
        key = Ed25519PrivateKey.generate()
        return cls(
            directory,
            generation,
            _birth(os.getpid()),
            key.public_key().public_bytes_raw().hex(),
            key.private_bytes_raw().hex(),
        )

    def readers(self) -> dict[str, str]:
        return {
            _DIR: str(self.directory),
            _LEASE: self.generation,
            _PARENT: canonical_json(self.supervisor),
            _PUBLIC: self.public,
        }

    def publisher(self) -> dict[str, str]:
        return {**self.readers(), _PRIVATE: self.private}


@dataclass(frozen=True, slots=True)
class FrontendPublisher:
    publication: FrontendPublication

    @classmethod
    def from_environment(cls) -> FrontendPublisher | None:
        private = os.environ.pop(_PRIVATE, None)
        if private is None:
            return None
        p = FrontendPublication(
            _directory(os.environ[_DIR]),
            _generation(os.environ[_LEASE]),
            _document(os.environ[_PARENT]),
            _hex(os.environ[_PUBLIC]),
            _hex(private),
        )
        _require(
            Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private))
            .public_key()
            .public_bytes_raw()
            .hex()
            == p.public,
            "Frontend writer signer differs",
        )
        return cls(p)

    def publish(self, node_pid: int, binary: Path, binary_sha256: str) -> bool:
        """Observe actual descendant listener of trusted worker's own Popen child."""
        p = self.publication
        _lease_alive(p.generation)
        supervisor = _validate_identity(p.supervisor)
        worker = _birth(os.getpid())
        _require(_parent(worker["pid"]) == supervisor["pid"], "Frontend worker parent changed")
        root = _birth(node_pid)
        _require(
            _parent(node_pid) == worker["pid"]
            and Path(root["binary"]) == binary
            and root["binary_sha256"] == binary_sha256,
            "Frontend Node root is not the observed owned child",
        )
        listeners = _listeners()
        if not listeners:
            return False
        _require(
            len(listeners) == 1
            and listeners[0].host == "127.0.0.1"
            and type(listeners[0].pid) is int,
            "Frontend listener not exact loopback singleton",
        )
        pid = listeners[0].pid
        assert isinstance(pid, int)
        chain = []
        for _ in range(_MAX_CHAIN):
            item = _birth(pid)
            _require(
                Path(item["binary"]) == binary and item["binary_sha256"] == binary_sha256,
                "Frontend descendant executable differs",
            )
            chain.append(item)
            if pid == node_pid:
                break
            pid = _parent(pid)
        _require(chain[-1] == root, "Frontend listener is not an owned Node descendant")
        chain.reverse()
        _validate_chain(supervisor, worker, chain)
        _require(_listeners() == listeners, "Frontend listener changed during publication")
        body = {
            "schema": _SCHEMA,
            "generation": p.generation,
            "supervisor": supervisor,
            "worker": worker,
            "node_chain": chain,
            "host": "127.0.0.1",
            "port": _PORT,
        }
        _signed_body(p.directory, body, p.private)
        return True

    def revoke(self) -> None:
        p = self.publication
        _signed_body(
            p.directory, {"schema": _SCHEMA, "generation": p.generation, "revoked": True}, p.private
        )


def _validate_chain(supervisor: dict[str, Any], worker: dict[str, Any], chain: list[Any]) -> None:
    _require(1 <= len(chain) <= _MAX_CHAIN, "Invalid frontend Node chain")
    parent = _validate_identity(supervisor)
    identities = [_validate_identity(worker)] + [_validate_identity(x) for x in chain]
    pids = {parent["pid"]}
    for item in identities:
        _require(
            item["pid"] not in pids
            and item["creation_ticks"] >= parent["creation_ticks"]
            and _parent(item["pid"]) == parent["pid"],
            "Frontend process ancestry changed",
        )
        pids.add(item["pid"])
        parent = item
    _require(
        all(
            x["binary"] == chain[0]["binary"] and x["binary_sha256"] == chain[0]["binary_sha256"]
            for x in chain
        ),
        "Frontend Node binary chain differs",
    )


@dataclass(frozen=True, slots=True)
class FrontendOwnerResolver:
    directory: Path
    generation: str
    supervisor: dict[str, Any]
    public: str

    @classmethod
    def from_environment(cls) -> FrontendOwnerResolver | None:
        if _PUBLIC not in os.environ:
            return None
        try:
            return cls(
                _directory(os.environ[_DIR]),
                _generation(os.environ[_LEASE]),
                _document(os.environ[_PARENT]),
                _hex(os.environ[_PUBLIC]),
            )
        except (DomainError, OSError, ValueError, TypeError, KeyError):
            return None

    def __call__(self, listener: Listener) -> bool:
        """Verify exact signed, live same-supervisor frontend listener."""
        try:
            _require(
                listener.host == "127.0.0.1"
                and listener.port == _PORT
                and type(listener.pid) is int,
                "Not the exact frontend listener",
            )
            _lease_alive(self.generation)
            supervisor = _validate_identity(self.supervisor)
            _require(_parent(os.getpid()) == supervisor["pid"], "API is not sibling of frontend")
            path = _directory(str(self.directory)) / "frontend.json"
            _require(
                path.is_file()
                and not path.is_symlink()
                and not path.is_junction()
                and path.resolve(strict=True) == path,
                "Frontend proof unavailable",
            )
            with path.open("rb") as stream:
                document = _document(stream.read(65537))
            _require(set(document) == {"body", "signature"}, "Invalid frontend proof envelope")
            body, signature = document["body"], document["signature"]
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(self.public)).verify(
                bytes.fromhex(signature),
                canonical_json(body).encode(),
            )
            _require(
                type(body) is dict
                and set(body)
                == {"schema", "generation", "supervisor", "worker", "node_chain", "host", "port"}
                and body["schema"] == _SCHEMA
                and body["generation"] == self.generation
                and body["supervisor"] == supervisor
                and body["host"] == listener.host
                and body["port"] == listener.port
                and type(body["node_chain"]) is list,
                "Frontend proof scope differs",
            )
            chain = body["node_chain"]
            _validate_chain(supervisor, body["worker"], chain)
            _require(
                chain[-1]["pid"] == listener.pid and _listeners() == (listener,),
                "Frontend listener does not match live owner",
            )
            _lease_alive(self.generation)
            return True
        except (
            DomainError,
            ProbeDeferred,
            InvalidSignature,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
        ):
            return False
