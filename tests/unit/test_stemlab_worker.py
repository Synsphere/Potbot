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


@pytest.mark.parametrize("option, expected", [({}, True), ({"allow_downloads": False}, False)])
def test_model_download_default_is_forwarded(tmp_path, monkeypatch, option, expected):
    import os

    (tmp_path / "a.wav").write_bytes(b"fixture")
    calls = []
    before = os.environ.get("HF_HOME")

    def analyze(path, output, **kwargs):
        assert kwargs["config"].allow_downloads is expected
        assert os.environ["HF_HOME"] == str(tmp_path / "models" / "huggingface")
        assert kwargs["config"].models == ("swift_f0",)
        output.mkdir()
        (output / "report.json").write_text("{}")
        calls.append(output)
        return {"status": "completed", "completed_count": 1}

    modules = {
        "stemlab": SimpleNamespace(__version__="fixture"),
        "stemlab.audio": SimpleNamespace(
            audio_info=lambda _: {"sample_rate": 48000, "duration_seconds": 2, "num_channels": 2}
        ),
        "stemlab.analysis.evidence": SimpleNamespace(
            EvidenceConfig=lambda **kwargs: SimpleNamespace(**kwargs), analyze_evidence=analyze
        ),
    }
    monkeypatch.setattr(worker, "import_module", modules.__getitem__)
    result = worker.execute_request(
        {"path": "a.wav", "profile": "pitch", **option},
        home=tmp_path,
        models_dir=tmp_path / "models",
    )
    assert result["summary"]["allow_downloads"] is expected
    assert (tmp_path / result["summary"]["results_path"] / "report.json").is_file()
    assert os.environ.get("HF_HOME") == before


@pytest.mark.parametrize("option", [None, 1, "false", []])
def test_download_option_requires_boolean(option):
    with pytest.raises(ValueError):
        worker.validate_request({"path": "a.wav", "profile": "pitch", "allow_downloads": option})
