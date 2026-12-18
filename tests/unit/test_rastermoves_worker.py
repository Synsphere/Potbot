from __future__ import annotations

import contextlib
import io
import json
import os
from types import SimpleNamespace

import pytest

from potbot.tools import rastermoves_worker as worker


def request(**updates):
    return {
        "action": "upscale_image",
        "path": "source.png",
        "output": "result.png",
        "model": "synthetic-2x",
        **updates,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"path": "../private"},
        {"path": "/etc/passwd"},
        {"output": "C:/output.png"},
        {"path": "a\\b"},
        {"path": "a//b"},
        {"path": "a/./b"},
        {"model": "https://example.com/model"},
        {"model": "../model"},
        {"output": "out.jpg"},
        {"scale": True},
        {"scale": 5},
        {"tile": 0},
        {"allow_downloads": 1},
        {"allow_downloads": None},
        {"device": "shell"},
        {"alpha": "discard"},
        {"model_file": "/host/model.pth"},
        {"external_plugins": True},
    ],
)
def test_rejects_extra_authority_and_bad_paths(change):
    with pytest.raises(ValueError):
        worker.validate_request(request(**change))


def test_catalogue_only_admits_discovery_fields():
    assert worker.validate_request({"action": "models", "query": "photo"})
    with pytest.raises(ValueError):
        worker.validate_request({"action": "models", "path": "/etc/passwd"})


def test_output_requires_new_physical_path(tmp_path):
    (tmp_path / "source.png").write_bytes(b"source")
    with pytest.raises(ValueError):
        worker.confined(tmp_path, "source.png", output=True)
    with pytest.raises(ValueError):
        worker.confined(tmp_path, "missing/out.png", output=True)
    assert worker.confined(tmp_path, "out.png", output=True) == tmp_path / "out.png"


@pytest.mark.parametrize("option, expected", [({}, False), ({"allow_downloads": False}, True)])
def test_download_default_and_offline_override_forwarded(tmp_path, monkeypatch, option, expected):
    (tmp_path / "source.png").write_bytes(b"source")
    calls = []
    old_tmp = os.environ.get("TMP")

    class Session:
        def __init__(self, model, **kwargs):
            calls.append(kwargs)
            assert os.environ["RASTERMOVES_CACHE"] == str(tmp_path / "models")
            assert os.environ["TMP"].startswith(str(tmp_path))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def upscale_file(self, source, output, **kwargs):
            assert kwargs["overwrite"] is False
            assert kwargs["report"] is True
            output.write_bytes(b"result")
            output.with_suffix(".png.json").write_text(
                json.dumps(
                    {
                        "model_id": "synthetic-2x",
                        "input_size": [8, 6],
                        "output_size": [16, 12],
                        "weight_sha256": "a" * 64,
                    }
                )
            )

    modules = {
        "rastermoves": SimpleNamespace(Upscaler=Session, __version__="fixture"),
        "PIL.Image": SimpleNamespace(
            open=lambda _: contextlib.nullcontext(SimpleNamespace(size=(8, 6)))
        ),
    }
    monkeypatch.setattr(worker, "import_module", modules.__getitem__)
    result = worker.execute_request(
        request(**option), home=tmp_path, models_dir=tmp_path / "models"
    )
    assert calls[0]["offline"] is expected
    assert calls[0]["external_plugins"] is False
    assert result["report"]["allow_downloads"] is not expected
    assert result["source"]["sha256"] == worker.sha256(tmp_path / "source.png")
    assert result["output"]["sha256"] == worker.sha256(tmp_path / "result.png")
    assert os.environ.get("TMP") == old_tmp
    assert len(worker.encode_result(result)) <= worker.WIRE_LIMIT


def test_catalogue_is_bounded_and_discloses_truncation(tmp_path, monkeypatch):
    calls = []

    class Registry:
        def __init__(self, cache, **kwargs):
            calls.append(kwargs)

        def search(self, query):
            return [
                SimpleNamespace(id=f"model-{i}", name="Example", scale=2, license="CC0")
                for i in range(25)
            ]

    monkeypatch.setattr(
        worker, "import_module", lambda _: SimpleNamespace(Registry=Registry, __version__="fixture")
    )
    result = worker.execute_request(
        {"action": "models"}, home=tmp_path, models_dir=tmp_path / "models"
    )
    assert len(result["models"]) == 20
    assert result["models_truncated"] is True
    assert result["report"]["total_matches"] == 25
    assert calls == [{"external_plugins": False}]


def test_symlinks_cannot_redirect_outputs(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    try:
        (tmp_path / "alias").symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Host requires privileges for symlinks")
    with pytest.raises(ValueError):
        worker.confined(tmp_path, "alias/result.png", output=True)


def test_video_callback_uses_native_integer_frame_count(tmp_path, monkeypatch):
    (tmp_path / "source.mp4").write_bytes(b"source")
    weight = tmp_path / "weights.onnx"
    weight.write_bytes(b"weights")

    class Session:
        spec = SimpleNamespace(id="synthetic-2x", license="CC0")
        weight_path = weight

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    def video(source, output, session, **kwargs):
        kwargs["on_frame"](1, 1)
        with pytest.raises(ValueError):
            kwargs["on_frame"](1801, 1801)
        output.write_bytes(b"video")

    monkeypatch.setattr(
        worker,
        "video_info",
        lambda *args, **kwargs: {
            "timestamps": ["0", "1/60"],
            "frames": 2,
            "width": 16,
            "height": 12,
            "audio_streams": 1,
            "source_time_base": "1/15360",
        },
    )
    modules = {
        "rastermoves": SimpleNamespace(Upscaler=Session, __version__="fixture"),
        "rastermoves.video": SimpleNamespace(upscale_video=video),
    }
    monkeypatch.setattr(worker, "import_module", modules.__getitem__)
    result = worker.execute_request(
        request(action="upscale_video", path="source.mp4", output="result.mp4"),
        home=tmp_path,
        models_dir=tmp_path / "models",
    )
    assert result["report"]["timestamps_verified"] is True
    assert (tmp_path / "result.mp4.json").is_file()


def test_worker_wire_is_the_sealed_typed_invocation(monkeypatch):
    wire = {
        "schema_version": 1,
        "operation_ref": worker.OPERATION,
        "input": {"type_ref": worker.REQUEST, "value": {"action": "models"}},
        "invocation_id": "00000000-0000-0000-0000-000000000001",
    }
    output = io.BytesIO()
    monkeypatch.setattr(worker.sys, "argv", ["worker", "/models/rastermoves"])
    monkeypatch.setattr(
        worker.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(wire).encode()))
    )
    monkeypatch.setattr(worker.sys, "stdout", SimpleNamespace(buffer=output))
    monkeypatch.setattr(worker, "execute_request", lambda *args, **kwargs: {"action": "models"})
    assert worker.main() == 0
    assert json.loads(output.getvalue())["type_ref"] == worker.RESULT


@pytest.mark.parametrize(
    "raw", [b'{"schema_version":1,"schema_version":1}', b'{"schema_version":NaN}', b"x" * 16001]
)
def test_ambiguous_or_oversized_wire_rejected(monkeypatch, raw):
    monkeypatch.setattr(worker.sys, "argv", ["worker", "/models/rastermoves"])
    monkeypatch.setattr(worker.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw)))
    assert worker.main() == 2
