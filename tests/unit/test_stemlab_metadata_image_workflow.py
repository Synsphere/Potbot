"""Guard the build-only default and exact tested OCI publication contract."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/stemlab-metadata-image.yml"


def _workflow():
    return yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_manual_build_defaults_to_no_publish_and_no_write_permissions():
    workflow = _workflow()
    assert workflow["on"]["workflow_dispatch"]["inputs"]["publish"]["default"] == "false"
    assert workflow["on"]["workflow_dispatch"]["inputs"]["publish"]["type"] == "boolean"
    assert workflow["permissions"] == {"contents": "read"}
    build = workflow["jobs"]["build"]
    assert build["permissions"] == {"contents": "read"}
    assert not any("docker/login-action" in step.get("uses", "") for step in build["steps"])
    assert not any("--push" in step.get("run", "") for step in build["steps"])


def test_publish_requires_explicit_main_dispatch_and_exact_tested_archive():
    workflow = _workflow()
    publish = workflow["jobs"]["publish"]
    gate = (
        "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"
        " && inputs.publish == true"
    )
    assert publish["if"] == gate
    assert publish["needs"] == "build"
    assert publish["permissions"] == {"contents": "read", "packages": "write", "id-token": "write"}
    upload = next(
        step
        for step in workflow["jobs"]["build"]["steps"]
        if step.get("with", {}).get("name") == "stemlab-metadata-tested-oci"
    )
    assert upload["if"] == gate
    assert upload["with"]["path"] == "/tmp/stemlab-metadata.oci.tar"
    runs = "\n".join(step.get("run", "") for step in publish["steps"])
    assert "sha256sum --check -" in runs
    assert '[[ "$observed" == "$MANIFEST_SHA256" ]]' in runs
    assert runs.index("sha256sum --check -") < runs.index("skopeo copy --preserve-digests")
    assert runs.index("skopeo copy --preserve-digests") < runs.index("cosign sign --yes")
    assert runs.rindex('[[ "$observed" == "$MANIFEST_SHA256" ]]') < runs.index("cosign sign --yes")
    assert "docker buildx build" not in runs
    assert "--push" not in runs


def test_smoke_is_networkless_and_source_uses_canonical_repo():
    dockerfile = (ROOT / "sandbox/image/stemlab-metadata.Dockerfile").read_text(encoding="utf-8")
    assert "RUN --network=none chmod 0555 /usr/local/libexec/potbot-stemlab-metadata" in dockerfile
    assert 'org.opencontainers.image.source="https://github.com/Synsphere/Potbot"' in dockerfile
