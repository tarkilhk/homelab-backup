"""Bound a cooperative host writer pause to one isolated helper invocation.

Writers hold a shared flock on the fixed heartbeat file over every mutation
and refresh it regularly under that lock. Only the short-lived guard owns
the exclusive lock. The SSH helper buffers the cut until the guard confirms
a fresh pulse. This requires cooperating writers on a local filesystem.
"""

from __future__ import annotations

import fcntl
import math
import os
import select
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_ALARM = "resume-required.prom"


def _pulse(directory: int, writer: int, timeout: float) -> None:
    before = os.fstat(writer)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = os.stat("writer", dir_fd=directory, follow_symlinks=False)
        if not os.path.samestat(current, before):
            raise RuntimeError("Writer changed")
        if current.st_mtime_ns > before.st_mtime_ns:
            return
        time.sleep(0.01)
    raise TimeoutError("Writer readiness unconfirmed")


def _guard(directory: int, pause: float, ready: float) -> bool:
    """Run in a separate host session, including after an SSH disconnect."""
    owner = os.fstat(directory)
    if owner.st_uid != os.geteuid() or stat.S_IMODE(owner.st_mode) != 0o700:
        raise PermissionError("Expected private writer control")
    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fd = os.open("writer", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb"):
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Invalid writer")
        _pulse(directory, fd, ready)
        # Arm before pausing. An unresolved alert also prevents a second attempt.
        alarm = os.open(_ALARM, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=directory)
        with os.fdopen(alarm, "wb", buffering=0) as latch:
            expires = time.time() + ready + pause + ready
            line = f"homelab_backup_resume_deadline_seconds {expires:.6f}\n".encode()
            if latch.write(line) != len(line):
                raise OSError("Incomplete resume alarm")
            os.fsync(latch.fileno())
        os.fsync(directory)
        deadline = time.monotonic() + ready
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Writer did not drain") from None
                time.sleep(0.01)
        try:
            deadline = time.monotonic() + pause
            os.write(1, b"1")
            # Closing the private pipe releases the pause even on SIGKILL.
            released = bool(select.select([0], [], [], pause)[0]) and time.monotonic() < deadline
        except BrokenPipeError:
            released = False
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
        _pulse(directory, fd, ready)
        os.unlink(_ALARM, dir_fd=directory)
        os.fsync(directory)
        return released


@contextmanager
def writer_barrier(
    control: Path, *, pause_seconds: float = 5.0, ready_seconds: float = 2.0
) -> Iterator[None]:
    """Accept a buffered cut only after locally verified writer resumption."""
    if not all(math.isfinite(t) and t > 0 for t in (pause_seconds, ready_seconds)):
        raise ValueError("Invalid writer deadline")
    if control.resolve(strict=True) != control:
        raise ValueError("Expected a fixed control directory")
    with subprocess.Popen(
        [sys.executable, "-I", __file__, str(control), str(pause_seconds), str(ready_seconds)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={},
        start_new_session=True,
    ) as guard:
        assert guard.stdin is not None and guard.stdout is not None
        try:
            if not select.select([guard.stdout], [], [], ready_seconds * 2 + 2)[0]:
                raise RuntimeError("Writer barrier timed out")
            if guard.stdout.read(1) != b"1":
                raise RuntimeError("Writer barrier unavailable")
            yield
        finally:
            guard.stdin.close()
            try:
                status = guard.wait(timeout=ready_seconds + 2)
            except subprocess.TimeoutExpired:
                guard.kill()
                raise RuntimeError("Writer resumption unconfirmed") from None
            if status:
                raise RuntimeError("Writer barrier failed or expired")


if __name__ == "__main__":
    root = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        sys.exit(0 if _guard(root, float(sys.argv[2]), float(sys.argv[3])) else 1)
    finally:
        os.close(root)
