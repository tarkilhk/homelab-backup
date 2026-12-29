"""Real process containment checks with synthetic work and no live services."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


def test_capture_deadline_reaps_detached_descendants(tmp_path: Path) -> None:
    # Run the supervisor in its own interpreter, as the scheduler does. The
    # grandchild creates a separate session just like the Profilarr worker.
    marker = tmp_path / "pid"
    program = """
import os, sys, signal, time
from pathlib import Path
from app.core.capture import _supervise

def run():
    if os.fork() == 0:
        os.setsid()
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        Path(sys.argv[1]).write_text(str(os.getpid()))
        time.sleep(10)
        os._exit(1)
    time.sleep(10)
    return {}

print(_supervise(run, 0.5))
"""
    check = subprocess.run(
        [sys.executable, "-c", program, str(marker)],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    assert "deadline" in check.stdout.lower()
    with pytest.raises(ProcessLookupError):
        os.kill(int(marker.read_text()), 0)


def test_supervisor_hides_untrusted_output() -> None:
    program = """
import os
from app.core.capture import _supervise
def run():
    os.write(1, b"private-marker")
    os.write(2, b"private-marker")
    raise RuntimeError("private-marker")
print(_supervise(run, 1))
"""
    check = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=5, check=True
    )
    assert "private-marker" not in check.stdout + check.stderr
    assert "failed" in check.stdout.lower()


def test_worker_round_trip_with_synthetic_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.capture import run_capture
    from app.core.plugins.base import BackupContext

    config = {"base_url": "https://invoice.invalid", "token": "private-marker"}
    profiles = tmp_path / "profiles.json"
    profiles.write_text(json.dumps({"test": {"plugin_name": "invoiceninja", "config": config}}))
    monkeypatch.setenv("HB_PROFILES_FILE", str(profiles))

    # Supply disposable dependencies only in this child interpreter. The real
    # module entry, private pipes, supervisor and artifact checks are exercised.
    program = """
import runpy, sys, types
from pathlib import Path
from app.core.plugins import loader
from app.core.plugins.sidecar import write_backup_sidecar
root = Path(sys.argv[1])
sys.modules["app.services.storage"] = types.SimpleNamespace(require_writable_repository=lambda: root)
class Synthetic:
    name = "invoiceninja"
    version = "fixture"
    async def backup(self, ctx):
        assert ctx.config["token"] == "private-marker"
        print(ctx.config)
        artifact = root / "test.backup"
        artifact.write_bytes(b"synthetic")
        write_backup_sidecar(str(artifact), self, ctx)
        return {"artifact_path": str(artifact)}
loader.get_plugin = lambda key: Synthetic()
runpy.run_module("app.core.capture", run_name="__main__")
"""
    run = subprocess.run

    def local(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert argv == [sys.executable, "-m", "app.core.capture"]
        return run([sys.executable, "-c", program, str(tmp_path)], **kwargs)

    monkeypatch.setattr("app.core.capture.subprocess.run", local)
    artifact = run_capture(
        "invoiceninja",
        BackupContext(job_id="1", target_id="1", config=config, metadata={"profile_id": "test"}),
    )
    assert artifact.path == str(tmp_path / "test.backup")
    assert artifact.size_bytes == len(b"synthetic")
    assert "private-marker" not in repr(artifact)


def test_raw_worker_input_cannot_override_approved_source(tmp_path: Path) -> None:
    # An isolated adapter must not become a second unbound plugin entry point.
    program = """
import runpy, sys, types
from pathlib import Path
from app.core.plugins import loader
root = Path(sys.argv[1])
def repository():
    (root / "unexpected-io").touch()
    return root
sys.modules["app.services.storage"] = types.SimpleNamespace(require_writable_repository=repository)
loader.get_plugin = lambda key: None
runpy.run_module("app.core.capture", run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(tmp_path)],
        input='{"plugin":"vaultwarden","context":{"job_id":"1","target_id":"2","config":{"container_name":"private-marker"}}}',
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert not (tmp_path / "unexpected-io").exists()
    assert "private-marker" not in result.stdout + result.stderr
    assert "error" in result.stdout
