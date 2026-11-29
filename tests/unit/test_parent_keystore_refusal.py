"""An authenticated refusal must never look like a pre-submission failure."""

from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace

import pytest

from potbot.syn_release import parent_keystore_client as client


@pytest.mark.parametrize("authenticated", [True, False])
def test_only_authenticated_parent_refusal_is_classified_as_answered(monkeypatch, authenticated):
    token = bytes.fromhex("12" * 32)

    class Channel:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, _):
            pass

        def sendall(self, raw):
            self.request = json.loads(raw)

        def makefile(self, *_args, **_options):
            unsigned = {
                "profile": client.RESPONSE_PROFILE,
                "request_id": self.request["request_id"],
                "response": {"ok": False, "error": "private synthetic detail"},
            }
            reply = {
                **unsigned,
                "mac": client._mac(token, unsigned) if authenticated else "00" * 32,
            }
            return io.BytesIO(client._canonical(reply) + b"\n")

    monkeypatch.setattr(client.socket, "create_connection", lambda *_args, **_options: Channel())
    expected = client.ParentKeystoreRefused if authenticated else client.ParentKeystoreError
    with pytest.raises(expected) as error:
        client.request_with_config(
            "127.0.0.1",
            1234,
            "SynHostCustody-" + "a" * 32,
            token,
            {"op": "health"},
            surface="syn-authenticator",
        )
    assert (isinstance(error.value, client.ParentKeystoreRefused)) is authenticated
    assert "private synthetic detail" not in str(error.value)


@pytest.mark.parametrize("answered", [True, False])
def test_legacy_bridge_keeps_refusal_and_transport_failure_distinct(monkeypatch, capsys, answered):
    monkeypatch.setattr(sys, "argv", ["public-fixture-client"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b'{"op":"health"}\n')))

    def refused(*_args, **_options):
        error = client.ParentKeystoreRefused if answered else client.ParentKeystoreError
        raise error("private synthetic detail")

    monkeypatch.setattr(client, "request", refused)
    assert client._legacy_main() == (0 if answered else 4)
    output = capsys.readouterr()
    assert "private synthetic detail" not in output.out + output.err
    if answered:
        assert json.loads(output.out)["ok"] is False
        assert output.err == ""
    else:
        assert output.out == ""
        assert output.err.strip() == "SYN_HOST_CUSTODY_FAILURE:connect-failed"
