"""Operator-pinned native local checkpoint and LoRA deployment provenance."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.serialization import content_hash

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,255}\Z")
_PREFIX = "application/vnd.ollama.image."
_MAX_MANIFEST = 256 * 1024


def explicit_native_tag(value: str) -> bool:
    return bool(_TAG.fullmatch(value) and ":" in value.rsplit("/", 1)[-1])


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate manifest key")
        result[key] = value
    return result


def _read_layers(path: Path, pin: str) -> dict[str, tuple[str, ...]]:
    try:
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("manifest path is not a canonical file")
        with path.open("rb") as stream:
            raw = stream.read(_MAX_MANIFEST + 1)
        if len(raw) > _MAX_MANIFEST or hashlib.sha256(raw).hexdigest() != pin:
            raise ValueError("manifest differs from pin")
        data = json.loads(raw, object_pairs_hook=_pairs)
        layers = data["layers"]
        if data["schemaVersion"] != 2 or not isinstance(layers, list) or not 1 <= len(layers) <= 64:
            raise ValueError("manifest layers differ from schema")
        parsed: dict[str, list[str]] = {}
        for layer in layers:
            media, digest = layer["mediaType"], layer["digest"]
            if (
                not isinstance(media, str)
                or not isinstance(digest, str)
                or not digest.startswith("sha256:")
                or not _DIGEST.fullmatch(digest[7:])
            ):
                raise ValueError("invalid content-addressed model layer")
            parsed.setdefault(media, []).append(digest[7:])
        return {kind: tuple(values) for kind, values in parsed.items()}
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise StateMismatchError("Native Ollama variant manifest could not be verified") from error


@dataclass(frozen=True, slots=True)
class LocalVariant:
    kind: Literal["checkpoint", "lora"]
    base_model: str
    base_manifest_sha256: str
    artifact_sha256: str
    base_manifest_path: Path
    deployment_manifest_path: Path

    @classmethod
    def from_dict(cls, raw: object) -> LocalVariant:
        required = {
            "kind",
            "base_model",
            "base_manifest_sha256",
            "artifact_sha256",
            "base_manifest_path",
            "deployment_manifest_path",
        }
        if (
            not isinstance(raw, dict)
            or set(raw) != required
            or raw["kind"] not in ("checkpoint", "lora")
            or not isinstance(raw["base_model"], str)
            or not explicit_native_tag(raw["base_model"])
            or ":cloud" in raw["base_model"].casefold()
            or any(
                not isinstance(raw[k], str) or not _DIGEST.fullmatch(raw[k])
                for k in ("base_manifest_sha256", "artifact_sha256")
            )
        ):
            raise InvalidInputError("Invalid exact local specialist provenance")
        for field in ("base_manifest_path", "deployment_manifest_path"):
            value = raw[field]
            if (
                not isinstance(value, str)
                or not 1 <= len(value) <= 2048
                or any(ord(ch) < 32 for ch in value)
                or not Path(value).is_absolute()
                or ".." in Path(value).parts
            ):
                raise InvalidInputError(
                    "Local specialist manifest paths must be absolute and canonical"
                )
        return cls(
            raw["kind"],
            raw["base_model"],
            raw["base_manifest_sha256"],
            raw["artifact_sha256"],
            Path(raw["base_manifest_path"]),
            Path(raw["deployment_manifest_path"]),
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "base_model": self.base_model,
            "base_manifest_sha256": self.base_manifest_sha256,
            "artifact_sha256": self.artifact_sha256,
            "base_manifest_path": str(self.base_manifest_path),
            "deployment_manifest_path": str(self.deployment_manifest_path),
        }

    def public_view(self, deployment: str) -> dict[str, str]:
        evidence = {
            "backend": "ollama",
            "kind": self.kind,
            "base_model": self.base_model,
            "base_manifest_sha256": self.base_manifest_sha256,
            "artifact_sha256": self.artifact_sha256,
            "deployment_manifest_sha256": deployment,
        }
        return {
            **evidence,
            "identity_sha256": content_hash({"schema": "potbot.local-variant/1", **evidence}),
        }

    def verify(self, deployment: str) -> None:
        if (
            not _DIGEST.fullmatch(deployment)
            or self.base_manifest_sha256 == deployment
            or self.base_manifest_path == self.deployment_manifest_path
        ):
            raise StateMismatchError("Native variant failed to declare a distinct deployment")
        base = _read_layers(self.base_manifest_path, self.base_manifest_sha256)
        variant = _read_layers(self.deployment_manifest_path, deployment)
        weights = base.get(_PREFIX + "model")
        adapted = variant.get(_PREFIX + "model")
        adapters = variant.get(_PREFIX + "adapter", ())
        if (
            not weights
            or len(weights) != 1
            or base.get(_PREFIX + "adapter")
            or self.kind == "lora"
            and (adapted != weights or adapters != (self.artifact_sha256,))
            or self.kind == "checkpoint"
            and (adapted != (self.artifact_sha256,) or adapted == weights or adapters)
        ):
            raise StateMismatchError(
                "Native variant model and adapter layers do not match the pins"
            )
