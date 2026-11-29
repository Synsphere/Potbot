"""One explicit Connect can start exact Root-installed services over pinned SSH."""

from __future__ import annotations

import base64
import secrets
import shlex
import zlib
from pathlib import Path
from typing import Any

from potbot.domain.errors import StateMismatchError
from potbot.domain.remote_provisioning import document, registration
from potbot.domain.serialization import canonical_json
from potbot.tools.remote_ssh import OpenSSH


class RemoteServiceActivation:
    def __init__(self, ssh: OpenSSH) -> None:
        self.ssh = ssh

    def start(self, profile: Any, source: dict[str, Any]) -> str:
        value = profile.value
        nonce = secrets.token_hex(32)
        packet = {
            "action": "activate",
            "profileSha256": value["target_services_sha256"],
            "nodeId": value["node_id"],
            "workspaceId": value["target_workspace_id"],
            "prepareReceiptSha256": value["prepare_receipt_sha256"],
            "manifestSha256": value["manifest_sha256"],
            "environmentSha256": value["environment_sha256"],
            "nonce": nonce,
        }
        code = Path(__file__).with_name("native_remote_services.py").read_bytes()
        encoded = base64.b64encode(zlib.compress(code)).decode("ascii")
        launcher = (
            "import base64,zlib;exec(compile(zlib.decompress(base64.b64decode('"
            + encoded
            + "')), '<potbot-native-services>', 'exec'))"
        )
        raw = self.ssh.execute(
            registration(source["review"]["input"]["node"]),
            "sudo -n -- /usr/bin/python3 -I -B -c " + shlex.quote(launcher),
            canonical_json(packet).encode(),
            timeout=120,
        )
        result = document(raw, 8192)
        if (
            set(result) != {"ok", "nonce", "result"}
            or result["ok"] is not True
            or result["nonce"] != nonce
            or type(result["result"]) is not dict
            or set(result["result"]) != {"state", "identitiesCreated", "keystoreUnlocked"}
            or result["result"]["state"] not in {"enrollment_required", "services_started"}
            or result["result"]["identitiesCreated"] is not False
            or result["result"]["keystoreUnlocked"] is not False
        ):
            raise StateMismatchError(
                "Native service activation was not confirmed by its original request"
            )
        return str(result["result"]["state"])
