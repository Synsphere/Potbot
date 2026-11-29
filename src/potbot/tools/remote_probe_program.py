"""Fixed, standalone read-only program transported through authenticated SSH."""

import json
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path


def running_systemd() -> bool:
    if not Path("/usr/bin/systemctl").is_file() or not Path("/run/systemd/system").is_dir():
        return False
    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", "is-system-running"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
        return result.stdout.strip() in {b"running", b"degraded"}
    except (OSError, subprocess.TimeoutExpired):
        return False


def main() -> None:
    raw = sys.stdin.buffer.read(8193)
    if len(raw) > 8192:
        raise ValueError
    value = json.loads(raw)
    if set(value) != {"nonce", "projectRoot"} or not re.fullmatch("[0-9a-f]{64}", value["nonce"]):
        raise ValueError
    root = Path(value["projectRoot"])
    if not root.is_absolute() or ".." in root.parts or str(root) != value["projectRoot"]:
        raise ValueError
    if str(root.resolve()) != str(root):
        raise ValueError
    storage = root
    while not storage.exists():
        storage = storage.parent
    if not storage.is_dir():
        raise ValueError
    release = platform.freedesktop_os_release() if sys.platform == "linux" else {}
    boot = Path("/proc/sys/kernel/random/boot_id")
    result = {
        "schema": "potbot.ssh-probe/1",
        "nonce": value["nonce"],
        "projectRoot": str(root),
        "observation": {
            "system": platform.system(),
            "os_id": release.get("ID", "unknown"),
            "os_version": release.get("VERSION_ID", "unknown"),
            "architecture": platform.machine(),
            "python_version": platform.python_version(),
            "boot_id": boot.read_text(encoding="ascii").strip() if boot.is_file() else "unknown",
            "systemd_running": running_systemd(),
            "available_disk_bytes": shutil.disk_usage(storage).free,
        },
    }
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(2) from None
