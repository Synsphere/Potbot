"""Linux qualification. Missing Bubblewrap or a rejected exec fails these checks."""

import asyncio
import json
import os
import sys

import pytest

from potbot.tools.coding_sandbox import CodingSandbox
from potbot.tools.interactive_supervisor import InteractiveProcessSupervisor
from potbot.tools.sandbox_environment import environment_fd
from potbot.tools.secrets import SecretReferenceProvider
from potbot.tools.supervisor import ProcessRequest, ProcessSupervisor
from potbot.workspace_sandbox import WorkspaceSandbox
from tests.fixtures.isolated_process import HOST_ONLY, SENTINEL, poison_host

pytestmark = pytest.mark.sandbox

# Only key names leave the test process, including on failures. Check both
# the initial interpreter and a real descendant launched without an env override.
PROBE = """
import json,os,subprocess,sys
names=json.loads(sys.argv[1])
def report():
    unexpected=[key for key,value in os.environ.items() if key in names or value==sys.argv[2]]
    assert not unexpected,unexpected
    assert os.environ['PATH']=='/usr/bin:/bin'
    assert os.environ['HOME']=='/tmp'
    assert os.environ['TMPDIR']=='/tmp'
    assert os.environ.get("NO_COLOR")==("1" if sys.argv[3]=="approved" else None)
    assert os.environ.get("BUILD_KEY")==("approved-fake-key" if sys.argv[4]=="secret" else None)
    print('clean',flush=True)
report()
"""
CHILD = """
subprocess.run([sys.executable,'-I','-c',sys.argv[5],*sys.argv[1:5]],check=True,timeout=5)
"""


def request(root, *, approved=False, secret=False):
    material = (
        SecretReferenceProvider({"test/key": "approved-fake-key"}).resolve(
            {"BUILD_KEY": "test/key"},
            permitted_references=frozenset({"test/key"}),
            permitted_environment=frozenset({"BUILD_KEY"}),
        )
        if secret
        else None
    )
    return ProcessRequest(
        (
            sys.executable,
            "-I",
            "-c",
            PROBE + CHILD,
            json.dumps(HOST_ONLY),
            SENTINEL,
            "approved" if approved else "default",
            "secret" if secret else "none",
            PROBE,
        ),
        root,
        root,
        sandbox_root=root,
        environment={"NO_COLOR": "1"} if approved else {},
        secret_material=material,
        timeout_ms=15000,
    )


def test_guest_and_descendants_drop_host_and_previous_run_settings(tmp_path, monkeypatch):
    poison_host(monkeypatch)
    monkeypatch.setenv("BUILD_KEY", SENTINEL)
    monkeypatch.setenv("NO_COLOR", SENTINEL)
    runner = ProcessSupervisor()
    for approved in (True, False):
        result = runner.run(request(tmp_path, approved=approved, secret=approved))
        assert result.outcome == "completed", result.error_code
        assert result.stdout == b"clean\nclean\n" and result.processes_stopped
        assert result.stderr == b""


def test_interactive_guest_and_child_do_not_inherit_the_host(tmp_path, monkeypatch):
    poison_host(monkeypatch)
    monkeypatch.setenv("BUILD_KEY", SENTINEL)
    monkeypatch.setenv("NO_COLOR", SENTINEL)

    async def check():
        runner = InteractiveProcessSupervisor()
        for approved in (True, False):
            async with await runner.open(request(tmp_path, approved=approved)) as proc:
                assert await asyncio.wait_for(proc.reader.read(), 10) == b"clean\nclean\n"
            assert proc.process.returncode == 0

    asyncio.run(check())


def test_coding_candidate_checks_do_not_inherit_parent_settings(tmp_path, monkeypatch):
    sandbox = WorkspaceSandbox.prepare(tmp_path / "sandbox")
    candidate = sandbox.path("candidates") / "small-project"
    candidate.mkdir()
    # Exercise the packaged adapter, including the second launcher and a
    # normal named check. Report only the names of unexpected variables.
    (candidate / "test_guest.py").write_text(
        "import os,unittest\n"
        "class Environment(unittest.TestCase):\n"
        "    def test_clean(self):\n"
        f"        self.assertFalse(set(os.environ).intersection({HOST_ONLY!r}))\n"
        f"        self.assertNotIn({SENTINEL!r},os.environ.values())\n"
        "        self.assertEqual(os.environ['HOME'],'/tmp')\n",
        encoding="utf-8",
    )
    poison_host(monkeypatch)
    code, output, _ = CodingSandbox(lambda: sandbox, "small-project")._call(
        candidate, "unittest", {}
    )
    assert code == 0 and b"Ran 1 test" in output and b"OK" in output


def test_guest_option_descriptor_is_private_and_immutable():
    fd = environment_fd({"BUILD_KEY": "approved-fake-key"})
    try:
        assert not os.get_inheritable(fd)
        assert os.read(fd, 4096) == b"--setenv\0BUILD_KEY\0approved-fake-key\0"
        with pytest.raises(OSError):
            os.write(fd, b"other")
    finally:
        os.close(fd)
