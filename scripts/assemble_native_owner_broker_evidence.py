"""Assemble a fixture-only candidate for the broker-inclusive signed recipe."""

import hashlib
import json
from pathlib import Path

import assemble_native_owner_fixture_evidence as base

ROOT = Path(__file__).resolve().parents[1]
E = ROOT / "benchmarks/evidence"
CURRENT = E / "2026-12-27-native-owner-broker-signed"


def main():
    recorded = E / "2026-12-27-native-owner-live-bridge"
    index = json.loads((recorded / "index.json").read_bytes())
    receipt = json.loads((recorded / "receipt.json").read_bytes())
    raw_receipt = (recorded / "receipt.json").read_bytes()
    receipt_lf = raw_receipt.replace(b"\r\n", b"\n")
    assert index["receipt_sha256"] in {
        hashlib.sha256(x).hexdigest()
        for x in (raw_receipt, receipt_lf, receipt_lf.replace(b"\n", b"\r\n"))
    }

    for path in (
        "src/potbot/tools/native_owner_broker_service.py",
        "src/potbot/tools/native_owner_operator_channel.py",
        "src/potbot/tools/native_owner_viewer_routes.py",
        "src/potbot/tools/browser_approval_proof.py",
    ):
        raw = (ROOT / path).read_bytes()
        # Git checkouts may store CRLF while the archived fixture was LF.
        alternatives = (
            raw,
            raw.replace(b"\r\n", b"\n"),
            raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"),
        )
        assert index["source_sha256"][path] in {hashlib.sha256(x).hexdigest() for x in alternatives}
    base.require_true(
        receipt,
        (
            "cross_uid_controller",
            "root_forged_prepare_proof_denied",
            "actual_http_setup_approval_viewer_relay",
            "root_pin_ledger_read_only",
            "two_scoped_runtimes_retired",
        ),
    )
    assert receipt["external_requests"] == 0 and receipt["production_qualified"] is False
    base.CURRENT = CURRENT
    raw, digest = base.assemble()
    (CURRENT / "fixture-candidate-v3.json").write_bytes(raw)
    print(digest)


if __name__ == "__main__":
    main()
