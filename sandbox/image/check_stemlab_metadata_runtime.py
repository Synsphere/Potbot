"""Actual worker smoke with a disposable synthetic WAV, no model or network."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import tempfile
import wave
from pathlib import Path
from uuid import uuid4

assert importlib.util.find_spec("torch") is None
with tempfile.TemporaryDirectory(dir="/home/.tmp") as tmp:
    root = Path(tmp)
    wav = root / "sample.wav"
    with wave.open(str(wav), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(44100)
        output.writeframes(b"\0" * 4410 * 4)
    sha = hashlib.sha256(wav.read_bytes()).hexdigest()
    wire = {
        "schema_version": 1,
        "operation_ref": "syn://thing/potbot-stemlab-metadata-v1",
        "invocation_id": str(uuid4()),
        "input": {
            "type_ref": "syn://type/potbot-stemlab-metadata-request-v1",
            "value": {"path": "sample.wav", "source_sha256": sha},
        },
    }

    def call(value):
        wire["input"]["value"] = value
        return subprocess.run(
            ["/usr/local/libexec/potbot-stemlab-metadata"],
            cwd=root,
            input=json.dumps(wire).encode(),
            capture_output=True,
            timeout=30,
        )

    result = call({"path": "sample.wav", "source_sha256": sha})
    assert result.returncode == 0
    value = json.loads(result.stdout)["value"]
    assert value["stemlab_version"] == "1.18.1"
    assert value["source_sha256"] == sha
    assert value["audio"]["num_frames"] == 4410 and value["audio"]["num_channels"] == 2
    assert value["audio"]["sample_rate"] == 44100
    assert value["audio"]["duration_seconds"] == 0.1
    for denied in (
        {"path": "sample.wav", "source_sha256": "0" * 64},
        {"path": "../sample.wav", "source_sha256": sha},
        {"path": "sample.wav", "source_sha256": sha, "profile": "pitch"},
    ):
        result = call(denied)
        assert result.returncode == 2 and not result.stdout
    os.symlink(wav, root / "alias.wav")
    assert call({"path": "alias.wav", "source_sha256": sha}).returncode == 2
    assert hashlib.sha256(wav.read_bytes()).hexdigest() == sha
print(json.dumps({"actual_stemlab_metadata": True, "negative_cases": 4, "source_unchanged": True}))
