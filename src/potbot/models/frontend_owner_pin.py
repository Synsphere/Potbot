"""Epoch-signed proof of the actual supervisor-owned loopback desktop frontend.

This only permits ignoring one authenticated non-model listener in the local
native placement observation. It never proves model availability, exempts an
Ollama owner, grants tools, or accepts a caller-provided PID/endpoint.
"""

from __future__ import annotations

import os
import re
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from potbot.domain.errors import DomainError, InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.publisher_resident_guard import Listener
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.owner_bound_transport import _digest, _process
from potbot.models.owner_pin_registry import _directory, _document, _hex

_DIR = "POTBOT_FRONTEND_OWNER_DIRECTORY"
_LEASE = "POTBOT_FRONTEND_OWNER_LEASE"
_PARENT = "POTBOT_FRONTEND_OWNER_SUPERVISOR"
_PUBLIC = "POTBOT_FRONTEND_OWNER_PUBLIC"
_PRIVATE = "POTBOT_FRONTEND_OWNER_KEY_SECRET"
_LAUNCHES = "POTBOT_FRONTEND_OWNER_LAUNCH_PINS"
ENV_NAMES = (_DIR, _LEASE, _PARENT, _PUBLIC, _PRIVATE, _LAUNCHES)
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


def _command_tail(pid: int) -> list[str]:
    import psutil

    try:
        args = psutil.Process(pid).cmdline()
        _require(
            bool(args) and all(type(x) is str for x in args), "Frontend child command unavailable"
        )
        return args[1:]
    except psutil.Error as error:
        raise InvalidInputError("Frontend child command unavailable") from error


def _launch_pins(commands: dict[str, list[str]], supervisor: dict[str, Any]) -> dict[str, Any]:
    """Trusted supervisor records expected command digest and both exact images."""
    pins = {}
    for role, prefix in (
        ("api", ["-m", "potbot.startup", "serve"]),
        ("frontend", ["-m", "potbot.frontend_worker"]),
    ):
        command = commands[role]
        _require(
            command[1 : 1 + len(prefix)] == prefix, "Unexpected supervised frontend/API command"
        )
        launcher = Path(command[0]).resolve(strict=True)
        _require(
            launcher == Path(sys.executable).resolve(strict=True),
            "Unexpected supervised Python launcher",
        )
        pins[role] = {
            "launcher_binary": str(launcher),
            "launcher_sha256": _digest(launcher),
            "child_binary": supervisor["binary"],
            "child_sha256": supervisor["binary_sha256"],
            "args_sha256": content_hash(command[1:]),
        }
    return pins


def _validate_launch_pins(pins: object) -> dict[str, Any]:
    _require(
        type(pins) is dict and set(pins) == {"api", "frontend"}, "Invalid frontend launch pins"
    )
    assert isinstance(pins, dict)
    for record in pins.values():
        _require(
            type(record) is dict
            and set(record)
            == {
                "launcher_binary",
                "launcher_sha256",
                "child_binary",
                "child_sha256",
                "args_sha256",
            },
            "Invalid frontend launch pin",
        )
        for key in ("launcher_binary", "child_binary"):
            _require(
                type(record[key]) is str and Path(record[key]).is_absolute(),
                "Invalid frontend launch image",
            )
        for key in ("launcher_sha256", "child_sha256", "args_sha256"):
            _hex(record[key])
    return pins


def _service_branch(
    supervisor: dict[str, Any], child: dict[str, Any], role: str, pins: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """One exact Windows venv redirector permitted, never generic ancestry."""
    supervisor = _validate_identity(supervisor)
    child = _validate_identity(child)
    parent_pid = _parent(child["pid"])
    _require(
        child["pid"] != supervisor["pid"]
        and child["creation_ticks"] >= supervisor["creation_ticks"],
        "Frontend child identity differs",
    )
    if pins is None:
        _require(parent_pid == supervisor["pid"], "Frontend worker parent changed")
        return [child]
    pin = _validate_launch_pins(pins)[role]
    _require(
        child["binary"] == pin["child_binary"]
        and child["binary_sha256"] == pin["child_sha256"]
        and content_hash(_command_tail(child["pid"])) == pin["args_sha256"],
        "Supervised child image or command differs",
    )
    if parent_pid == supervisor["pid"]:
        return [child]
    _require(sys.platform == "win32", "Non-Windows indirect frontend child")
    launcher = _birth(parent_pid)
    _require(
        launcher["pid"] not in {supervisor["pid"], child["pid"]}
        and _parent(launcher["pid"]) == supervisor["pid"]
        and supervisor["creation_ticks"] <= launcher["creation_ticks"] <= child["creation_ticks"]
        and launcher["binary"] == pin["launcher_binary"]
        and launcher["binary_sha256"] == pin["launcher_sha256"]
        and content_hash(_command_tail(launcher["pid"])) == pin["args_sha256"],
        "Unverified Windows Python redirector",
    )
    _require(
        _validate_identity(launcher) == launcher and _parent(child["pid"]) == launcher["pid"],
        "Frontend redirector changed",
    )
    return [launcher, child]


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
    launch_pins: dict[str, Any] | None = None

    @classmethod
    def create(
        cls, root: Path, generation: str, commands: dict[str, list[str]] | None = None
    ) -> FrontendPublication:
        _generation(generation)
        _directory(str(root))
        directory = root / secrets.token_hex(32)
        directory.mkdir(mode=0o700)
        key = Ed25519PrivateKey.generate()
        supervisor = _birth(os.getpid())
        return cls(
            directory,
            generation,
            supervisor,
            key.public_key().public_bytes_raw().hex(),
            key.private_bytes_raw().hex(),
            _launch_pins(commands, supervisor) if commands is not None else None,
        )

    def readers(self) -> dict[str, str]:
        return {
            _DIR: str(self.directory),
            _LEASE: self.generation,
            _PARENT: canonical_json(self.supervisor),
            _PUBLIC: self.public,
            **(
                {_LAUNCHES: canonical_json(self.launch_pins)}
                if self.launch_pins is not None
                else {}
            ),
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
            _validate_launch_pins(_document(os.environ[_LAUNCHES]))
            if _LAUNCHES in os.environ
            else None,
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
        worker_branch = _service_branch(supervisor, worker, "frontend", p.launch_pins)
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
        _validate_chain(supervisor, worker, chain, p.launch_pins, worker_branch)
        _require(_listeners() == listeners, "Frontend listener changed during publication")
        body = {
            "schema": _SCHEMA,
            "generation": p.generation,
            "supervisor": supervisor,
            "worker": worker,
            "node_chain": chain,
            **({"worker_branch": worker_branch} if p.launch_pins is not None else {}),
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


def _validate_chain(
    supervisor: dict[str, Any],
    worker: dict[str, Any],
    chain: list[Any],
    pins: dict[str, Any] | None = None,
    worker_branch: list[Any] | None = None,
) -> None:
    _require(1 <= len(chain) <= _MAX_CHAIN, "Invalid frontend Node chain")
    observed = _service_branch(supervisor, worker, "frontend", pins)
    if pins is not None:
        _require(observed == worker_branch, "Signed frontend worker branch changed")
    parent = observed[-1]
    identities = [_validate_identity(x) for x in chain]
    pids = {supervisor["pid"], *(item["pid"] for item in observed)}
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
    launch_pins: dict[str, Any] | None = None
    api_branch: list[dict[str, Any]] | None = None

    @classmethod
    def from_environment(cls) -> FrontendOwnerResolver | None:
        if _PUBLIC not in os.environ:
            return None
        try:
            supervisor = _document(os.environ[_PARENT])
            pins = (
                _validate_launch_pins(_document(os.environ[_LAUNCHES]))
                if _LAUNCHES in os.environ
                else None
            )
            branch = (
                _service_branch(supervisor, _birth(os.getpid()), "api", pins)
                if pins is not None
                else None
            )
            return cls(
                _directory(os.environ[_DIR]),
                _generation(os.environ[_LEASE]),
                supervisor,
                _hex(os.environ[_PUBLIC]),
                pins,
                branch,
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
            if self.launch_pins is None:
                _require(
                    _parent(os.getpid()) == supervisor["pid"], "API is not sibling of frontend"
                )
            else:
                _require(
                    _service_branch(supervisor, _birth(os.getpid()), "api", self.launch_pins)
                    == self.api_branch,
                    "API supervisor branch changed",
                )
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
                == (
                    {"schema", "generation", "supervisor", "worker", "node_chain", "host", "port"}
                    | ({"worker_branch"} if self.launch_pins is not None else set())
                )
                and body["schema"] == _SCHEMA
                and body["generation"] == self.generation
                and body["supervisor"] == supervisor
                and body["host"] == listener.host
                and body["port"] == listener.port
                and type(body["node_chain"]) is list,
                "Frontend proof scope differs",
            )
            chain = body["node_chain"]
            _validate_chain(
                supervisor, body["worker"], chain, self.launch_pins, body.get("worker_branch")
            )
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
