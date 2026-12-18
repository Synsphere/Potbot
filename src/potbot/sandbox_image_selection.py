"""Administrator-selected immutable sandbox variants, retained across restarts."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.syn_release.contracts import COMMIT, digest, document, fields
from potbot.syn_release.mesh_endpoint import root_path

SIGNERS = {
    "media-v1": "https://github.com/Synsphere/Potbot/.github/workflows/media-worker-image.yml@refs/heads/main",
    "system-v1": "https://github.com/Synsphere/Potbot/.github/workflows/sandbox-system-image.yml@refs/heads/main",
    "pixelcue-v1": "https://github.com/Synsphere/Potbot/.github/workflows/pixelcue-worker-image.yml@refs/heads/main",
}


@dataclass(frozen=True)
class ImageSelection:
    variant: str
    source_commit: str
    image_digest: str | None = None
    pixelcue_models_root: Path | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.variant, str)
            or self.variant not in SIGNERS
            or not isinstance(self.source_commit, str)
            or not COMMIT.fullmatch(self.source_commit)
        ):
            raise InvalidInputError("Sandbox image variant or source identity is invalid")
        if self.image_digest is not None:
            digest(self.image_digest)
        models = self.pixelcue_models_root
        if self.variant == "pixelcue-v1":
            if (
                self.image_digest is None
                or models is None
                or not models.is_absolute()
                or models.name != "models"
                or ".." in models.parts
            ):
                raise InvalidInputError(
                    "PixelCue requires a pinned image and project-local models root"
                )
        elif self.variant == "media-v1":
            if self.image_digest is None or models is not None:
                raise InvalidInputError(
                    "Media image needs a digest and canonical staging model routes"
                )
        elif models is not None:
            raise InvalidInputError("System image selection cannot replace the model library")

    @property
    def signer(self) -> str:
        return SIGNERS[self.variant]

    @classmethod
    def parse(cls, raw: bytes, workspace_id: UUID) -> ImageSelection:
        value = fields(
            document(raw),
            {
                "profile",
                "workspace_id",
                "variant",
                "source_commit",
                "image_digest",
                "pixelcue_models_root",
            },
        )
        if value["profile"] != "potbot.sandbox-image-selection/1" or value["workspace_id"] != str(
            workspace_id
        ):
            raise ScopeDeniedError("Sandbox image selection belongs to a different workspace")
        if value["pixelcue_models_root"] is not None and not isinstance(
            value["pixelcue_models_root"], str
        ):
            raise InvalidInputError("Sandbox model path must be text")
        return cls(
            value["variant"],
            value["source_commit"],
            value["image_digest"],
            Path(value["pixelcue_models_root"])
            if value["pixelcue_models_root"] is not None
            else None,
        )


def installed_selection(workspace_id: UUID, default_source: str) -> ImageSelection:
    path = Path("/etc/potbot/workspaces") / workspace_id.hex / "sandbox-image.json"
    if not path.exists() and not path.is_symlink():
        return ImageSelection("system-v1", default_source)
    info = root_path(path)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or info.st_nlink != 1
        or info.st_size > 65536
    ):
        raise ScopeDeniedError("Sandbox image selection must be administrator-owned")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as reader:
        if os.fstat(reader.fileno()) != info:
            raise ScopeDeniedError("Sandbox image selection changed during read")
        raw = reader.read(65537)
    return ImageSelection.parse(raw, workspace_id)
