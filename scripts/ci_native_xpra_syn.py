"""Keep disposable native Syn sessions alive for the real Xpra/Qt CI exercise.

The measured runtime imports only its own pinned Syn source fixture. Public
transport pins cross a Root-owned file; no user credential or identity is used.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import stat
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--syn-scripts", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--done", type=Path, required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--target-node", required=True)
    args = parser.parse_args()
    assert sys.platform == "linux" and os.getuid() == 0
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert str(UUID(args.workspace)) == args.workspace
    assert str(UUID(args.target_node)) == args.target_node
    assert args.syn_scripts == Path.cwd() / ".potbot/native-xpra-syn/scripts"
    assert args.syn_scripts.resolve(strict=True) == args.syn_scripts
    assert args.metadata.parent == args.done.parent
    folder = args.metadata.parent
    assert folder.parent == Path("/var/lib") and folder.name.startswith("potbot-xpra-ci-")
    assert folder.resolve(strict=True) == folder and folder.stat().st_uid == 0
    assert not folder.stat().st_mode & 0o022

    def interrupted(*unused):
        raise SystemExit("Disposable composed fixture interrupted; retiring owned native sessions")

    signal.signal(signal.SIGTERM, interrupted)
    sys.path.insert(0, str(args.syn_scripts))
    from ci_native_host import main as native_main

    def exercise(metadata):
        assert metadata["profile"] == "syn.native-route-fixture/1"
        temporary = args.metadata.with_suffix(".pending")
        assert not args.metadata.exists()
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as writer:
            writer.write(json.dumps(metadata, sort_keys=True).encode())
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, args.metadata)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if args.done.exists():
                info = args.done.lstat()
                assert stat.S_ISREG(info.st_mode) and info.st_uid == 0
                assert not info.st_mode & 0o077 and 0 < info.st_size <= 4096
                result = json.loads(args.done.read_bytes())
                assert result == {"result": "passed", "native_Syn_stream": True}, result
                return result
            time.sleep(0.02)
        raise AssertionError("Composed Xpra/Qt acceptance did not release its native transport")

    sys.argv = [str(args.syn_scripts / "ci_native_host.py"), "--python", str(args.python)]
    native_main(
        workspace_id=args.workspace,
        node_ids=(str(uuid4()), args.target_node),
        transport_exercise=exercise,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
