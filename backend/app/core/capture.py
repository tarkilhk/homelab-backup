"""Time-bound one capture and its validation in a disposable Linux process."""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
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
_OUTER_TIMEOUT_SECONDS = CAPTURE_DEADLINE_SECONDS + _STOP_SECONDS + 10
_dispatch_lock = threading.Lock()
_accepting = True
_active: set[subprocess.Popen[bytes]] = set()


class Failure(StrEnum):
    PROFILE = "Target requires an approved source profile"
    STOPPED = "Backup service is shutting down"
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
        original = root.stat(follow_symlinks=False)
        identity = (original.st_dev, original.st_ino)
        ctx.metadata = {**(ctx.metadata or {}), "repository_identity": identity}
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
    from app.services.storage import repository_root

    try:
        current_root = repository_root()
        current = current_root.stat(follow_symlinks=False)
        if (
            current_root != root
            or (current.st_dev, current.st_ino) != identity
            or artifact.path.stat(follow_symlinks=False).st_dev != original.st_dev
        ):
            raise CaptureError(Failure.STORE)
    except OSError:
        raise CaptureError(Failure.STORE) from None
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
    # Keep the subreaper alive during group termination so it can also stop
    # workers that started their own sessions before our outer deadline.
    stopping = False

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, request_stop)
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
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
            if stopping:
                return {"error": Failure.STOPPED}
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


def start_captures() -> None:
    global _accepting
    with _dispatch_lock:
        _accepting = True


def close_dispatch() -> None:
    global _accepting
    with _dispatch_lock:
        _accepting = False


def _signal_group(process: subprocess.Popen[bytes], sig: signal.Signals) -> None:
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


def _stop_groups(processes: list[subprocess.Popen[bytes]]) -> None:
    for process in processes:
        _signal_group(process, signal.SIGTERM)
    deadline = time.monotonic() + _STOP_SECONDS + 1
    for process in processes:
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        # A non-cooperating child can retain the pipe after its leader exits.
        _signal_group(process, signal.SIGKILL)
        process.wait()


def stop_captures() -> None:
    close_dispatch()
    with _dispatch_lock:
        active = list(_active)
    _stop_groups(active)


def run_capture(plugin_name: str, ctx: BackupContext) -> CapturedArtifact:
    # The request contains secrets. Never put it in argv, env, logs or files.
    request = json.dumps({"plugin": plugin_name, "context": asdict(ctx)}).encode()
    try:
        # Launch and register atomically with respect to shutdown.
        with _dispatch_lock:
            if not _accepting:
                raise CaptureError(Failure.STOPPED)
            proc = subprocess.Popen(
                [sys.executable, "-m", "app.core.capture"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            _active.add(proc)
        try:
            with proc:
                try:
                    output, _ = proc.communicate(request, timeout=_OUTER_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    _stop_groups([proc])
                    raise CaptureError(Failure.DEADLINE) from None
                except BaseException:
                    _stop_groups([proc])
                    raise
        finally:
            with _dispatch_lock:
                _active.discard(proc)
        if not _accepting:
            raise CaptureError(Failure.STOPPED)
        if proc.returncode:
            raise CaptureError(Failure.FAILED)
        result = json.loads(output)
        if "error" in result:
            raise CaptureError(Failure(result["error"]))
        return CapturedArtifact(**result)
    except (OSError, TypeError, ValueError):
        raise CaptureError(Failure.FAILED) from None


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    context = BackupContext(**payload["context"])
    response = _supervise(
        lambda: asdict(_capture(payload["plugin"], context)), CAPTURE_DEADLINE_SECONDS
    )
    print(json.dumps(response))
