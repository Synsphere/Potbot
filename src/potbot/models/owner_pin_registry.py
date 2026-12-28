"""Manager-signed local owner incarnations for one supervisor epoch.

Readers receive only public keys, never the manager signing key. An old,
foreign or altered pin cannot authorize placement. The resolver still requires
a live exact process, and the transport independently verifies the socket.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.owner_bound_transport import ModelPin, OwnerPin, _digest, _process

_EPOCH = "POTBOT_PLACEMENT_OWNER_EPOCH"
_DIRECTORY = "POTBOT_PLACEMENT_OWNER_DIRECTORY"
_SIGNER = "POTBOT_PLACEMENT_OWNER_SIGNER"
_TRUST = "POTBOT_PLACEMENT_OWNER_TRUST"
ENV_NAMES = (_EPOCH, _DIRECTORY, _SIGNER, _TRUST)
_SHA = re.compile(r"[0-9a-f]{64}")
_MAX = 65536


def _hex(value: object) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise InvalidInputError("Invalid placement owner pin")
    return value


def _directory(value: str) -> Path:
    path = Path(value)
    if (
        not path.is_absolute()
        or not path.is_dir()
        or path.resolve(strict=True) != path
        or path.is_symlink()
        or path.is_junction()
    ):
        raise InvalidInputError("Invalid placement owner directory")
    return path


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInputError("Duplicate placement owner pin field")
        result[key] = value
    return result


def _document(value: bytes | str) -> dict[str, Any]:
    if len(value) > _MAX:
        raise InvalidInputError("Oversized placement owner pin")
    obj = json.loads(value, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise InvalidInputError("Invalid placement owner pin document")
    return obj


def _pin_dict(pin: OwnerPin) -> dict[str, Any]:
    return {
        "runner": pin.runner.to_dict(),
        "pid": pin.pid,
        "creation_ticks": pin.creation_ticks,
        "binary": str(pin.binary),
        "binary_sha256": pin.binary_sha256,
        "manager_nonce": pin.manager_nonce,
        "store_profile_sha256": pin.store_profile_sha256,
        "models": [
            {
                "model": item.model,
                "manifest": item.manifest,
                "generation": item.generation.to_dict(),
            }
            for item in pin.models
        ],
    }


def _parse_pin(value: object) -> OwnerPin:
    if not isinstance(value, dict) or set(value) != {
        "runner",
        "pid",
        "creation_ticks",
        "binary",
        "binary_sha256",
        "manager_nonce",
        "store_profile_sha256",
        "models",
    }:
        raise InvalidInputError("Unexpected placement owner pin fields")
    models = value["models"]
    if not isinstance(models, list) or not 1 <= len(models) <= 128:
        raise InvalidInputError("Invalid placement owner model inventory")
    if any(
        not isinstance(row, dict) or set(row) != {"model", "manifest", "generation"}
        for row in models
    ):
        raise InvalidInputError("Invalid placement owner model fields")
    return OwnerPin(
        LocalOllamaRunner.from_dict(value["runner"]),
        value["pid"],
        value["creation_ticks"],
        Path(value["binary"]),
        _hex(value["binary_sha256"]),
        _hex(value["manager_nonce"]),
        _hex(value["store_profile_sha256"]),
        tuple(
            ModelPin(
                row["model"],
                _hex(row["manifest"]),
                LocalGenerationProfile.from_dict(row["generation"]),
            )
            for row in models
        ),
    )


@dataclass(frozen=True, slots=True)
class PublicationEpoch:
    directory: Path
    epoch: str
    public: dict[int, str]
    private: dict[int, str] = field(repr=False)

    def readers(self) -> dict[str, str]:
        return {
            _DIRECTORY: str(self.directory),
            _EPOCH: self.epoch,
            _TRUST: canonical_json({str(port): key for port, key in self.public.items()}),
        }

    def manager(self, port: int) -> dict[str, str]:
        return {_DIRECTORY: str(self.directory), _EPOCH: self.epoch, _SIGNER: self.private[port]}


def create_publication_epoch(root: Path, ports: tuple[int, ...]) -> PublicationEpoch:
    """Caller is the operator supervisor; one fresh signing key per child port."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if (
        not ports
        or len(ports) > 128
        or len(set(ports)) != len(ports)
        or any(type(p) is not int or not 1 <= p <= 65535 for p in ports)
    ):
        raise InvalidInputError("Invalid placement owner epoch ports")
    root = root.resolve(strict=True)
    _directory(str(root))
    epoch = secrets.token_hex(32)
    directory = root / epoch
    directory.mkdir(mode=0o700)
    public, private = {}, {}
    for port in ports:
        key = Ed25519PrivateKey.generate()
        public[port] = key.public_key().public_bytes_raw().hex()
        private[port] = key.private_bytes_raw().hex()
    return PublicationEpoch(directory, epoch, public, private)


@dataclass(frozen=True, slots=True)
class OwnerPublisher:
    directory: Path
    epoch: str
    port: int
    signing_key: str = field(repr=False)

    @classmethod
    def from_environment(cls, port: int) -> OwnerPublisher | None:
        # Never pass the private signer to a subsequent child.
        key = os.environ.pop(_SIGNER, None)
        if key is None:
            return None
        return cls(_directory(os.environ[_DIRECTORY]), _hex(os.environ[_EPOCH]), port, _hex(key))

    def _write(self, pin: OwnerPin | None) -> None:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        _directory(str(self.directory))
        if pin is not None and pin.runner.port != self.port:
            raise InvalidInputError("Placement owner port differs from signer scope")
        body = {
            "schema": 1,
            "epoch": self.epoch,
            "port": self.port,
            "pin": _pin_dict(pin) if pin else None,
        }
        encoded = canonical_json(body).encode("utf-8")
        signature = (
            Ed25519PrivateKey.from_private_bytes(bytes.fromhex(self.signing_key))
            .sign(encoded)
            .hex()
        )
        raw = canonical_json({"body": body, "signature": signature}).encode("utf-8")
        if len(raw) > _MAX:
            raise InvalidInputError("Oversized signed owner receipt")
        final = self.directory / f"{self.port}.json"
        temp = self.directory / f".{self.port}-{secrets.token_hex(16)}.tmp"
        try:
            with temp.open("xb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            if final.is_symlink() or final.is_junction():
                raise InvalidInputError("Linked placement owner receipt")
            os.replace(temp, final)
        finally:
            temp.unlink(missing_ok=True)

    def publish(
        self,
        runner: LocalOllamaRunner,
        pid: int,
        binary: Path,
        binary_sha: str,
        store_profile_sha: str,
        models: tuple[ModelPin, ...],
    ) -> OwnerPin:
        """Publish only the verified actual child process, not a socket guess."""
        if runner.port != self.port:
            raise InvalidInputError("Owner publication port mismatch")
        with _process(pid) as (birth, image, alive):
            if image != binary.resolve(strict=True) or _digest(image) != binary_sha or not alive():
                raise InvalidInputError("Managed owner process does not match startup pin")
            pin = OwnerPin(
                runner,
                pid,
                birth,
                image,
                binary_sha,
                secrets.token_hex(32),
                store_profile_sha,
                models,
            )
            self._write(pin)
            return pin

    def revoke(self) -> None:
        self._write(None)


@dataclass(frozen=True, slots=True)
class OwnerResolver:
    directory: Path
    epoch: str
    public: dict[int, str]

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> OwnerResolver | None:
        values = os.environ if env is None else env
        raw = values.get(_TRUST)
        if raw is None:
            return None
        keys = _document(raw)
        if (
            not keys
            or len(keys) > 128
            or any(not re.fullmatch(r"[1-9][0-9]{0,4}", p) or int(p) > 65535 for p in keys)
        ):
            raise InvalidInputError("Invalid owner public roster")
        return cls(
            _directory(values[_DIRECTORY]),
            _hex(values[_EPOCH]),
            {int(port): _hex(key) for port, key in keys.items()},
        )

    def __call__(self, runner: LocalOllamaRunner) -> OwnerPin | None:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        from potbot.domain.errors import DomainError

        try:
            key = self.public.get(runner.port)
            if key is None:
                return None
            path = _directory(str(self.directory)) / f"{runner.port}.json"
            if not path.is_file() or path.is_symlink() or path.resolve(strict=True) != path:
                return None
            with path.open("rb") as source:
                document = _document(source.read(_MAX + 1))
            if set(document) != {"body", "signature"} or not isinstance(document["body"], dict):
                return None
            signature = document["signature"]
            if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{128}", signature):
                return None
            body = document["body"]
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(
                bytes.fromhex(signature), canonical_json(body).encode("utf-8")
            )
            if (
                set(body) != {"schema", "epoch", "port", "pin"}
                or body["schema"] != 1
                or body["epoch"] != self.epoch
                or body["port"] != runner.port
                or body["pin"] is None
            ):
                return None
            pin = _parse_pin(body["pin"])
            if pin.runner != runner:
                return None
            with _process(pin.pid) as (birth, image, alive):
                if birth != pin.creation_ticks or image != pin.binary or not alive():
                    return None
            return pin
        except (
            DomainError,
            InvalidSignature,
            ValueError,
            TypeError,
            KeyError,
            OSError,
            RecursionError,
        ):
            return None
