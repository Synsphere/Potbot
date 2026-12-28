"""Signed supervisor owner receipts. No model endpoint is accessed."""

import json
import os
import sys
from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.models import owner_pin_registry as registry
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.owner_bound_transport import ModelPin, _digest, _process

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows verified process identity")


@pytest.fixture
def signed(tmp_path, monkeypatch):
    epoch = registry.create_publication_epoch(tmp_path.resolve(), (11455, 11453))
    env = epoch.manager(11455)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    publisher = registry.OwnerPublisher.from_environment(11455)
    assert publisher is not None
    assert registry._SIGNER not in os.environ
    resolver = registry.OwnerResolver.from_environment(epoch.readers())
    assert resolver is not None
    runner = LocalOllamaRunner(11455, "gpu")
    with _process(os.getpid()) as (_, image, alive):
        assert alive()
        binary = image
    models = (
        ModelPin(
            "fixture:latest",
            "a" * 64,
            LocalGenerationProfile(4096, 2, 99, False, 7, 128, 60, minimum_vram_fraction=0.9),
        ),
    )
    pin = publisher.publish(runner, os.getpid(), binary, _digest(binary), "b" * 64, models)
    return epoch, publisher, resolver, runner, pin


def test_public_readers_never_receive_private_signer_and_signed_pin_is_revocable(signed):
    epoch, publisher, resolver, runner, pin = signed
    assert registry._SIGNER not in epoch.readers()
    assert registry._TRUST not in epoch.manager(11455)
    assert not set(epoch.private.values()) & set(epoch.public.values())
    assert epoch.private[11455] != epoch.private[11453]
    assert resolver(runner) == pin
    assert resolver(LocalOllamaRunner(11455, "cpu")) is None
    publisher.revoke()
    assert resolver(runner) is None


def test_altered_receipt_and_wrong_epoch_rejected(signed):
    epoch, publisher, resolver, runner, pin = signed
    path = epoch.directory / "11455.json"
    original = path.read_bytes()
    document = json.loads(original)
    document["body"]["pin"]["pid"] = 1
    path.write_text(json.dumps(document), encoding="utf-8")
    assert resolver(runner) is None
    path.write_bytes(original)
    assert replace(resolver, epoch="c" * 64)(runner) is None
    assert replace(resolver, public={11455: epoch.public[11453]})(runner) is None
    assert resolver(runner) == pin


def test_signed_stale_birth_and_port_binding(signed):
    _, publisher, resolver, runner, pin = signed
    publisher._write(replace(pin, creation_ticks=1))
    assert resolver(runner) is None
    with pytest.raises(InvalidInputError, match="port differs"):
        publisher._write(replace(pin, runner=LocalOllamaRunner(11453, "gpu")))
    with pytest.raises(InvalidInputError, match="startup pin"):
        publisher.publish(
            runner, os.getpid(), pin.binary, "d" * 64, pin.store_profile_sha256, pin.models
        )
