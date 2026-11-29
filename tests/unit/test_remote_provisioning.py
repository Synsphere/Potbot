"""SSH authority, exact native progress and offline signed material boundaries."""

import copy
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.credentials import CredentialStore
from potbot.desktop_provisioning_state import ProvisioningJournal
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.remote_provisioning import (
    document,
    inspection,
    inspection_for_prepare,
    proof,
    public_progress,
    registration,
    review,
)
from potbot.domain.serialization import canonical_json
from potbot.tools.remote_preflight import ReleasePin
from potbot.tools.remote_release_material import NativeReleaseCache
from potbot.tools.remote_ssh import (
    OpenSSH,
    RemoteFailure,
    bind_identity,
    checked_prepare_reply,
    credential_name,
    load_identity,
    run_bounded,
)
from tests.remote_provisioning_fixtures import (
    MemoryVault,
    context_for,
    inspect_review,
    inspection_receipt,
    prepare_review,
    prepared_receipt,
    progress,
    signed_bundle,
)


def test_setup_proof_binds_exact_owner_scope_registration_and_action():
    value = inspect_review()
    context = context_for(value["input"])
    expected = proof(context, value, "fixture-token-" * 4)
    changed = copy.deepcopy(value)
    changed["input"]["project_root"] += "-changed"
    assert proof(context, changed, "fixture-token-" * 4) != expected
    assert proof(context, value, "other-token-" * 4) != expected
    changed["input"]["node"]["workspace_id"] = str(uuid4())
    with pytest.raises(ScopeDeniedError):
        review(changed, context)
    value["confirm"] = False
    with pytest.raises(InvalidInputError):
        review(value)


@pytest.mark.parametrize(
    "raw", [b'{"confirm":true,"confirm":false}', b'{"x":NaN}', b"[]", b"{" * 2000]
)
def test_unambiguous_bounded_json(raw):
    with pytest.raises(InvalidInputError):
        document(raw)


@pytest.mark.parametrize(
    "field",
    [
        "nonce",
        "projectRoot",
        "registrationSha256",
        "sshFingerprint",
        "authenticatedSSH",
        "remoteRouteQualified",
    ],
)
def test_inspection_rejects_substituted_binding_and_escalated_readiness(field):
    value = inspect_review()
    receipt = inspection_receipt(value)
    receipt[field] = (
        True
        if field == "remoteRouteQualified"
        else False
        if field == "authenticatedSSH"
        else "changed"
    )
    with pytest.raises(InvalidInputError):
        inspection(receipt, registration(value["input"]["node"]), value["input"]["project_root"])


def test_prepare_requires_exact_fresh_authenticated_facts():
    value = inspect_review()
    receipt = inspection_receipt(value)
    inspected = progress(value, "inspected", receipt)
    accepted = prepare_review(inspected)
    context = context_for(accepted["input"])
    inspection_for_prepare(accepted, receipt, context, datetime.now(UTC))
    with pytest.raises(InvalidInputError):
        inspection_for_prepare(accepted, receipt, context, datetime.now(UTC) + timedelta(minutes=6))
    accepted["input"]["observation"]["available_disk_bytes"] -= 1
    with pytest.raises(InvalidInputError):
        inspection_for_prepare(accepted, receipt, context, datetime.now(UTC))


@pytest.mark.parametrize(
    "field,value",
    [
        ("servicesActivated", True),
        ("runtimeQualified", True),
        ("phase", "invented"),
        ("packages", []),
        ("bootId", str(uuid4())),
        ("manifestSha256", "f" * 64),
    ],
)
def test_progress_rejects_false_prepared_receipts(field, value):
    inspected = inspect_review()
    accepted = prepare_review(progress(inspected, "inspected", inspection_receipt(inspected)))
    receipt = prepared_receipt(accepted)
    receipt[field] = value
    with pytest.raises(InvalidInputError):
        public_progress(
            progress(accepted, "prepared", receipt), accepted, context_for(accepted["input"])
        )


def test_immutable_private_requests_restore_original_ids_without_submission(tmp_path):
    value = inspect_review()
    context = context_for(value["input"])
    journal = ProvisioningJournal(tmp_path / "private/requests")
    journal.save(str(context.workspace_id), str(context.principal_id), value)
    journal.save(str(context.workspace_id), str(context.principal_id), value)
    assert journal.load(str(context.workspace_id), str(context.principal_id)) == [value]
    assert len(list(journal.storage.directory.iterdir())) == 1
    assert journal.load(str(uuid4()), str(context.principal_id)) == []


def test_ssh_uses_only_bound_native_reference_pinned_key_and_fixed_options(tmp_path, monkeypatch):
    from potbot.tools import remote_ssh

    value = inspect_review()
    node = registration(value["input"]["node"])
    private = tmp_path / "existing-native-key"
    private.write_text("SYNTHETIC KEY FILE - MUST NOT BE READ BY PYTHON")
    private.chmod(0o600)
    vault = MemoryVault()
    store = CredentialStore("fixture", backend=vault)
    bind_identity(store, node, "file", private)
    assert load_identity(store, node).path == private
    executable = tmp_path / "ssh-executable-fixture"
    executable.touch()
    monkeypatch.setenv("PROGRAMDATA", "fixture-required-windows-location")
    monkeypatch.setenv("PRIVATE_PROVIDER_TOKEN", "must-not-enter-ssh")

    def execute(argv, packet, environment, timeout):
        assert argv[:6] == [str(executable), "-F", "none", "-T", "-a", "-x"]
        for required in (
            "StrictHostKeyChecking=yes",
            "IdentityAgent=none",
            "ProxyCommand=none",
            "ProxyJump=none",
            "ForwardAgent=no",
            "HostKeyAlgorithms=ssh-ed25519",
        ):
            assert required in argv
        assert "PRIVATE_PROVIDER_TOKEN" not in environment
        assert environment["PROGRAMDATA"] == "fixture-required-windows-location"
        known = next(item for item in argv if item.startswith("UserKnownHostsFile="))
        path = Path(known.split('"')[1])
        assert path.read_text().strip().endswith(node.ssh_public_key)
        request = json.loads(packet)
        return canonical_json(
            {
                "schema": "potbot.ssh-probe/1",
                "nonce": request["nonce"],
                "projectRoot": request["projectRoot"],
                "observation": inspection_receipt(value)["observation"],
            }
        ).encode()

    monkeypatch.setattr(remote_ssh, "run_bounded", execute)
    receipt = OpenSSH(store, tmp_path / "native-ssh", executable=executable).inspect(
        node, value["input"]["project_root"]
    )
    assert receipt["authenticatedSSH"] and not receipt["remoteRouteQualified"]
    changed = registration({**node.to_dict(), "generation": node.generation + 1})
    with pytest.raises(RemoteFailure, match="binding_invalid"):
        load_identity(store, changed)
    assert len(vault.values) == 1 and credential_name(node) in next(iter(vault.values))[1]
    assert all("SYNTHETIC KEY FILE" not in item for item in vault.values.values())


@pytest.mark.parametrize(
    "source,reason",
    [
        ("import time;time.sleep(10)", "ssh_timeout"),
        ("print('x'*100000)", "ssh_response_outside_bound"),
        (
            "import sys;sys.stderr.write('Permission denied SECRET');sys.exit(255)",
            "ssh_authentication_failed",
        ),
    ],
)
def test_owned_ssh_process_is_bounded_and_diagnostics_do_not_escape(source, reason):
    with pytest.raises(RemoteFailure, match=reason) as failure:
        run_bounded([sys.executable, "-c", source], b"", dict(os.environ), 1)
    assert "SECRET" not in str(failure.value)


def test_offline_bundle_checks_signature_all_bytes_lock_and_primary_version(tmp_path):
    pin = signed_bundle(tmp_path)
    verified = NativeReleaseCache(tmp_path).verified(ReleasePin(**pin))
    assert verified["pin"] == pin and len(verified["files"]) == 2
    payload = tmp_path / "syn" / pin["manifest_sha256"] / "payload.zip"
    payload.write_bytes(payload.read_bytes() + b"tampered")
    with pytest.raises(RemoteFailure, match="bundle_invalid"):
        NativeReleaseCache(tmp_path).verified(ReleasePin(**pin))
    bad = signed_bundle(tmp_path / "wrong-version", metadata_version="2.0.0")
    with pytest.raises(RemoteFailure, match="bundle_invalid"):
        NativeReleaseCache(tmp_path / "wrong-version").verified(ReleasePin(**bad))


def test_signature_root_cannot_be_substituted_with_the_downloaded_bundle(tmp_path):
    pin = signed_bundle(tmp_path)
    pin["signer_root_sha256"] = "c" * 64
    with pytest.raises(RemoteFailure, match="bundle_invalid"):
        NativeReleaseCache(tmp_path).verified(ReleasePin(**pin))


@pytest.mark.parametrize("lineage", ["main", "phase3-preview"])
def test_append_only_native_provisioning_migration_is_next_in_both_lineages(lineage):
    from potbot.persistence.schema import application_migrations

    migrations = application_migrations(lineage=lineage)
    assert [item.version for item in migrations] == list(range(1, len(migrations) + 1))
    latest = migrations[59]
    assert latest.name == "remote_provisioning_schema"
    assert latest.workspace_tables == latest.append_only_tables == ("remote_provisioning_events",)


@pytest.mark.parametrize(
    "reason,nonce,expected",
    [
        ("native_directory_conflict", "a" * 64, "native_directory_conflict"),
        ("PRIVATE_PROVIDER_SECRET", "a" * 64, "native_prepare_reply_invalid"),
        ("native_directory_conflict", "b" * 64, "native_prepare_reply_invalid"),
    ],
)
def test_native_failures_expose_only_known_public_codes_for_this_command(reason, nonce, expected):
    with pytest.raises(RemoteFailure, match=expected) as failure:
        checked_prepare_reply(
            {"ok": False, "nonce": nonce, "reason": reason}, "a" * 64, mutate=True
        )
    assert failure.value.uncertain and "PRIVATE" not in str(failure.value)


def test_native_success_reply_still_requires_a_real_boolean_and_scoped_receipt():
    value = {"ok": True, "nonce": "a" * 64, "receipt": {"fixture": True}}
    assert checked_prepare_reply(value, "a" * 64, mutate=False) == value["receipt"]
    with pytest.raises(RemoteFailure):
        checked_prepare_reply({**value, "ok": 1}, "a" * 64, mutate=False)


@pytest.mark.parametrize("supplied", [None, "ü" * 64, {}])
def test_noncanonical_native_setup_proofs_fail_closed_without_type_errors(supplied):
    from potbot.tools.remote_provisioner import NativeProvisioner

    accepted = inspect_review()
    context = context_for(accepted["input"])
    operator = NativeProvisioner("unused", "potbot", context, "fixture-token-" * 4, None, None)
    row = {
        "principal_id": context.principal_id,
        "idempotency_key": str(context.principal_id) + ":" + accepted["requestId"],
        "result": {
            "review": accepted,
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "proof": supplied,
        },
    }
    with pytest.raises(ScopeDeniedError):
        operator.authenticate(row)
