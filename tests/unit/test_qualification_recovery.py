import os

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.qualification_recovery import retain_interrupted_probe


@pytest.mark.skipif(os.name != "posix", reason="WSL owner and mode checks")
def test_one_cold_retry_preserves_evidence_and_rejects_reports(tmp_path):
    root = tmp_path.resolve() / ("a" * 64)
    root.mkdir(mode=0o700)
    marker = root / ".qualification-in-progress"
    marker.touch(mode=0o600)
    (root / "audit").write_bytes(b"unchanged")
    report = root / "summary.json"
    report.write_bytes(b"{}")
    with pytest.raises(CapabilityUnavailableError):
        retain_interrupted_probe(root, os.geteuid())
    report.unlink()
    retain_interrupted_probe(root, os.geteuid())
    assert not root.exists()
    archived = root.with_name(".interrupted-" + root.name)
    assert (archived / "audit").read_bytes() == b"unchanged"
    root.mkdir(mode=0o700)
    marker.touch(mode=0o600)
    with pytest.raises(CapabilityUnavailableError):
        retain_interrupted_probe(root, os.geteuid())
    assert marker.exists()
