from types import SimpleNamespace

import pytest

from potbot.tools import stemlab_worker as worker


@pytest.mark.parametrize("path", ["../a.wav", "/a.wav", "C:/a.wav", "a//b", "a/./b", "a\\b"])
def test_rejects_paths(path):
    with pytest.raises(ValueError):
        worker.validate_request({"path": path, "profile": "sonic"})


@pytest.mark.parametrize(
    "payload",
    [
        {"path": "a.wav", "profile": "full"},
        {"path": "a.wav", "profile": "sonic", "allow_download": True},
        {"path": "a.wav", "profile": None},
    ],
)
def test_rejects_uninstalled_options(payload):
    with pytest.raises(ValueError):
        worker.validate_request(payload)


def test_native_api_and_scratch_cleanup(tmp_path, monkeypatch):
    (tmp_path / "a.wav").write_bytes(b"fixture")
    scratch_paths = []

    def sonic(path, output):
        assert path == (tmp_path / "a.wav").resolve()
        assert output.parent == tmp_path
        scratch_paths.append(output)
        (output / "curve").write_bytes(b"scratch")
        return {"loudness": {}, "timbre": {}, "stereo": None}

    modules = {
        "stemlab": SimpleNamespace(__version__="fixture"),
        "stemlab.audio": SimpleNamespace(
            audio_info=lambda _: {"sample_rate": 48000, "duration_seconds": 2, "num_channels": 2}
        ),
        "stemlab.analysis.sonic": SimpleNamespace(analyze_sonic_features=sonic),
    }
    monkeypatch.setattr(worker, "import_module", modules.__getitem__)
    result = worker.execute_request(
        {"path": "a.wav", "profile": "sonic"}, home=tmp_path, models_dir=tmp_path / "models"
    )
    assert result["stemlab_version"] == "fixture"
    assert len(result["source_sha256"]) == 64
    assert all(not path.exists() for path in scratch_paths)
    assert len(worker.encode_result(result)) <= worker.WIRE_LIMIT


def test_nonfinite_output_rejected():
    with pytest.raises(ValueError):
        worker.encode_result({"measurement": float("nan")})
