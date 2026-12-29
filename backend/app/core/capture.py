"""Time-bound one capture and its validation in a disposable Linux process."""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable

from app.core.plugins.artifacts import validate_backup_artifact
from app.core.plugins.base import BackupContext
from app.core.plugins.loader import get_plugin

# Allow the longest (one hour) native capture to run its cleanup first.
CAPTURE_DEADLINE_SECONDS = 3660
_STOP_SECONDS = 5
_MAX_RESPONSE = 4096


class Failure(StrEnum):
    PROFILE = "Target requires an approved source profile"
    DEADLINE = "Backup capture exceeded its deadline"
    STORE = "Backup repository is unavailable or not writable"
    ACCESS = "Backup source access denied"
    CONNECTION = "Backup source connection failed"
    INVALID = "Backup artifact validation failed"
    FAILED = "Backup capture failed"


class CaptureError(RuntimeError):
    def __init__(self, failure: Failure) -> None:
        self.failure = failure
        super().__init__(failure.value)


@dataclass(frozen=True)
class CapturedArtifact:
    path: str
    size_bytes: int
    sha256: str


def _repository() -> Path:
    from app.services.storage import require_writable_repository

    return require_writable_repository()


def _capture(plugin_name: str, ctx: BackupContext) -> CapturedArtifact:
    from app.core.profiles import ProfileError, bound_source

    # The fresh interpreter must reject raw input and a profile revoked or
    # rebound between dispatch and execution, before touching the repository.
    ref = json.dumps({"profile_id": (ctx.metadata or {}).get("profile_id")})
    try:
        profile = bound_source(plugin_name, ref)
    except ProfileError:
        raise CaptureError(Failure.PROFILE) from None
    if profile.config != ctx.config:
        raise CaptureError(Failure.PROFILE)
    ctx.config = profile.config
    try:
        root = _repository()
    except OSError:
        raise CaptureError(Failure.STORE) from None
    try:
        plugin = get_plugin(plugin_name)
        result = asyncio.run(plugin.backup(ctx))
    except TimeoutError:
        raise CaptureError(Failure.DEADLINE) from None
    except PermissionError:
        raise CaptureError(Failure.ACCESS) from None
    except ConnectionError:
        raise CaptureError(Failure.CONNECTION) from None
    except (Exception, asyncio.CancelledError):
        raise CaptureError(Failure.FAILED) from None
    try:
        path = Path(result["artifact_path"])
        if not path.resolve(strict=True).is_relative_to(root.resolve(strict=True)):
            raise ValueError
        artifact = validate_backup_artifact(str(path), plugin, ctx)
    except (OSError, KeyError, TypeError, ValueError):
        raise CaptureError(Failure.INVALID) from None
    return CapturedArtifact(str(artifact.path), artifact.size_bytes, artifact.sha256)


def _stop_children() -> None:
    """Reap all workers, even those which created their own session (Profilarr)."""
    deadline = time.monotonic() + _STOP_SECONDS
    while time.monotonic() < deadline:
        try:
            if os.waitpid(-1, os.WNOHANG)[0]:
                continue
        except ChildProcessError:
            return
        # Only this single-threaded supervisor can reap these direct children,
        # so their PIDs cannot be recycled while we signal them. Descendants
        # are adopted here as soon as their parent exits.
        for child in Path("/proc/thread-self/children").read_text().split():
            try:
                os.kill(int(child), signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.01)
    raise TimeoutError("Capture worker cleanup deadline exceeded")


def _supervise(work: Callable[[], dict[str, Any]], timeout: float) -> dict[str, Any]:
    """Run only in a fresh interpreter, never fork the threaded scheduler."""
    pr_set_child_subreaper = 36
    if ctypes.CDLL(None).prctl(pr_set_child_subreaper, 1, 0, 0, 0) != 0:
        return {"error": Failure.FAILED}
    # Refuse to launch if this runtime cannot enumerate adopted children.
    Path("/proc/thread-self/children").read_text()
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(reader)
            with open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), 1)
                os.dup2(sink.fileno(), 2)
            try:
                response = work()
            except CaptureError as exc:
                response = {"error": exc.failure}
            except BaseException:
                response = {"error": Failure.FAILED}
            data = json.dumps(response).encode()
            if len(data) <= _MAX_RESPONSE:
                os.write(writer, data)
        finally:
            os._exit(0)
    os.close(writer)
    deadline = time.monotonic() + timeout
    try:
        while not os.waitpid(pid, os.WNOHANG)[0]:
            if time.monotonic() >= deadline:
                return {"error": Failure.DEADLINE}
            time.sleep(0.05)
        os.set_blocking(reader, False)
        reply = os.read(reader, _MAX_RESPONSE)
        if not reply:
            return {"error": Failure.FAILED}
        result: dict[str, Any] = json.loads(reply)
        return result
    finally:
        os.close(reader)
        _stop_children()


def run_capture(plugin_name: str, ctx: BackupContext) -> CapturedArtifact:
    # The request contains secrets. Never put it in argv, env, logs or files.
    request = json.dumps({"plugin": plugin_name, "context": asdict(ctx)}).encode()
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "app.core.capture"],
            input=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=CAPTURE_DEADLINE_SECONDS + _STOP_SECONDS + 10,
            check=True,
        )
        result = json.loads(proc.stdout)
        if "error" in result:
            raise CaptureError(Failure(result["error"]))
        return CapturedArtifact(**result)
    except subprocess.TimeoutExpired:
        raise CaptureError(Failure.DEADLINE) from None
    except (subprocess.CalledProcessError, OSError, TypeError, ValueError):
        raise CaptureError(Failure.FAILED) from None


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    context = BackupContext(**payload["context"])
    response = _supervise(
        lambda: asdict(_capture(payload["plugin"], context)), CAPTURE_DEADLINE_SECONDS
    )
    print(json.dumps(response))
