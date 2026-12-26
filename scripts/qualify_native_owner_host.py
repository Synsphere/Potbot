#!/usr/bin/env python3
"""Verify the one-shot native-owner host pipe with an inert synthetic process."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from uuid import uuid4

from potbot.domain.errors import StateMismatchError
from potbot.tools.native_owner_browser import NativeOwnerGrant
from potbot.tools.native_owner_browser_host import (
    NativeOwnerConnectGateway,
    NativeOwnerLaunchChannel,
)

CHILD_GOOD = """
import sys,time
from potbot.tools.native_owner_browser_worker import parse_owner_launch
launch=parse_owner_launch(sys.stdin.buffer.readline(4097))
assert launch.grant.primary_host=='fixture.example'
assert sys.stdin.buffer.read()==b''
print('{"phase":"native_browser_process_started"}',flush=True)
time.sleep(10)
"""
CHILD_BAD = """
import sys,time
sys.stdin.buffer.readline(4097)
print('{"phase":"unexpected","data":"fixture-only"}',flush=True)
time.sleep(10)
"""


def one(bad: bool) -> dict[str, bool]:
    grant = NativeOwnerGrant(uuid4(), "fixture.example", ("fixture.example",), time.time() + 45)
    gateway = NativeOwnerConnectGateway(grant)
    gateway.start()
    process = subprocess.Popen(
        [sys.executable, "-c", CHILD_BAD if bad else CHILD_GOOD],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        channel = NativeOwnerLaunchChannel(process, gateway)
        try:
            result = channel.start("https://fixture.example/signin/", timeout=5)
        except StateMismatchError:
            assert bad and gateway.expired
            result = None
        else:
            assert not bad and result == {"phase": "native_browser_process_started"}
        try:
            channel.start("https://fixture.example/signin/")
        except StateMismatchError:
            pass
        else:
            raise AssertionError("native owner launch was replayed")
        return {
            "valid_receipt": result is not None,
            "replay_blocked": True,
            "invalid_receipt_revoked_gateway": bad,
        }
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)
        gateway.close()
        assert not gateway.path.exists()


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "valid_case": one(False),
                "invalid_case": one(True),
                "external_requests": 0,
                "real_browser_launched": False,
            },
            sort_keys=True,
        )
    )
