import json

import pytest

from potbot.evaluation import local_campaign


def test_failed_windows_mirror_does_not_lose_or_abort_native_checkpoint(tmp_path, monkeypatch):
    real_save = local_campaign.save_json
    native, mirror = tmp_path / "state.json", tmp_path / "mirror.json"
    state = {"episodes": 2088, "scientific_result": "retained"}

    def save(path, value):
        if path == mirror:
            raise OSError(5, "authored bridge failure")
        real_save(path, value)

    monkeypatch.setattr(local_campaign, "save_json", save)
    local_campaign.publish_state(native, state, mirror)
    retained = json.loads(native.read_bytes())
    assert retained["episodes"] == 2088 and retained["scientific_result"] == "retained"
    assert retained["progress_delivery_error"]["type"] == "OSError"
    assert not mirror.exists()


def test_native_only_progress_never_attempts_host_filesystem(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(local_campaign, "save_json", lambda path, value: calls.append(path))
    local_campaign.publish_state(tmp_path / "native.json", {"episodes": 1})
    assert calls == [tmp_path / "native.json"]


def test_native_checkpoint_failure_remains_fatal(tmp_path, monkeypatch):
    def fail(path, value):
        raise OSError(5, "authored native disk failure")

    monkeypatch.setattr(local_campaign, "save_json", fail)
    with pytest.raises(OSError, match="native disk failure"):
        local_campaign.publish_state(tmp_path / "native.json", {}, tmp_path / "mirror.json")


def test_non_io_programming_errors_are_not_hidden(tmp_path, monkeypatch):
    native, mirror = tmp_path / "native.json", tmp_path / "mirror.json"
    real_save = local_campaign.save_json

    def save(path, value):
        if path == mirror:
            raise ValueError("authored format defect")
        real_save(path, value)

    monkeypatch.setattr(local_campaign, "save_json", save)
    with pytest.raises(ValueError, match="format defect"):
        local_campaign.publish_state(native, {"episodes": 1}, mirror)
    assert json.loads(native.read_bytes()) == {"episodes": 1}
