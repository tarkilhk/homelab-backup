"""Disposable file writer shared with the isolated SSH export fixtures."""

from __future__ import annotations

import fcntl
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest

from app.primary.barrier import writer_barrier

_WRITER = """
import fcntl, os, sys, time
if len(sys.argv) > 2:
    sys.path.insert(0, sys.argv[2])
    from pathlib import Path
    from tests.remote_dmz import update_recording
with open(sys.argv[1], "ab") as writer:
    while True:
        fcntl.flock(writer, fcntl.LOCK_SH)
        # The synthetic service holds this lock across each complete mutation.
        if len(sys.argv) > 2:
            update_recording(Path(sys.argv[3]), writer.tell())
        writer.write(b".")
        writer.flush()
        fcntl.flock(writer, fcntl.LOCK_UN)
        time.sleep(0.02)
"""


@contextmanager
def running_writer(
    control: Path, *, speakr: Path | None = None
) -> Iterator[subprocess.Popen[bytes]]:
    control.mkdir(mode=0o700, exist_ok=True)
    pulse = control / "writer"
    pulse.touch(mode=0o600)
    initial = pulse.stat().st_mtime_ns
    command = [sys.executable, "-I", "-c", _WRITER, str(pulse)]
    if speakr:
        command.extend([str(Path(__file__).resolve().parents[1]), str(speakr)])
    with subprocess.Popen(command) as writer:
        try:
            deadline = time.monotonic() + 5
            while pulse.stat().st_mtime_ns == initial:
                assert writer.poll() is None and time.monotonic() < deadline
                time.sleep(0.01)
            yield writer
        finally:
            writer.kill()


def wait_paused(control: Path, timeout: float = 5.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with (control / "writer").open("rb") as writer:
            try:
                fcntl.flock(writer, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return (control / "writer").stat().st_mtime_ns
        time.sleep(0.01)
    raise AssertionError("Writer was never paused")


def wait_resumed(control: Path, paused_stamp: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (control / "writer").stat().st_mtime_ns > paused_stamp and not (
            control / "resume-required.prom"
        ).exists():
            return
        time.sleep(0.01)
    raise AssertionError("Writer did not resume")


def test_exclusive_pause_and_resume_before_success(tmp_path: Path) -> None:
    with running_writer(tmp_path):
        with writer_barrier(tmp_path):
            stamp = wait_paused(tmp_path)
            with pytest.raises(RuntimeError):
                with writer_barrier(tmp_path):
                    pytest.fail("Second export entered")
            time.sleep(0.08)
            assert (tmp_path / "writer").stat().st_mtime_ns == stamp
        assert (tmp_path / "writer").stat().st_mtime_ns > stamp
        assert not (tmp_path / "resume-required.prom").exists()


def test_export_exception_still_resumes_writer(tmp_path: Path) -> None:
    with running_writer(tmp_path):
        with pytest.raises(ValueError, match="fixture"):
            with writer_barrier(tmp_path):
                stamp = wait_paused(tmp_path)
                raise ValueError("fixture")
        wait_resumed(tmp_path, stamp)


def test_local_watchdog_releases_stalled_export_and_refuses_success(tmp_path: Path) -> None:
    with running_writer(tmp_path):
        with pytest.raises(RuntimeError):
            with writer_barrier(tmp_path, pause_seconds=0.3):
                stamp = wait_paused(tmp_path)
                wait_resumed(tmp_path, stamp, timeout=2)


@pytest.mark.parametrize("writer_survives", [True, False])
def test_killed_helper_cannot_strand_writer_or_silence_alarm(
    tmp_path: Path, writer_survives: bool
) -> None:
    helper_code = """
from app.primary.barrier import writer_barrier
from pathlib import Path
import time, sys
with writer_barrier(Path(sys.argv[1]), pause_seconds=30, ready_seconds=0.5):
    time.sleep(60)
"""
    with running_writer(tmp_path) as writer:
        with subprocess.Popen([sys.executable, "-c", helper_code, str(tmp_path)]) as helper:
            try:
                stamp = wait_paused(tmp_path)
                if not writer_survives:
                    writer.kill()
                    writer.wait(timeout=2)
            finally:
                helper.kill()
        if writer_survives:
            wait_resumed(tmp_path, stamp, timeout=2)
        else:
            time.sleep(0.7)
            assert (tmp_path / "resume-required.prom").is_file()
            with (tmp_path / "writer").open("rb") as gate:
                fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)


def test_failed_resume_blocks_export_even_after_writer_returns(tmp_path: Path) -> None:
    with running_writer(tmp_path) as writer:
        with pytest.raises(RuntimeError):
            with writer_barrier(tmp_path, ready_seconds=0.3):
                writer.kill()
                writer.wait(timeout=2)
    assert (tmp_path / "resume-required.prom").is_file()
    with running_writer(tmp_path):
        with pytest.raises(RuntimeError):
            with writer_barrier(tmp_path):
                pytest.fail("Unresolved local alarm ignored")


def test_stopped_writer_is_not_touched(tmp_path: Path) -> None:
    pulse = tmp_path / "writer"
    pulse.write_bytes(b"stopped")
    with pytest.raises(RuntimeError):
        with writer_barrier(tmp_path, ready_seconds=0.2):
            pytest.fail("Inactive source entered")
    assert pulse.read_bytes() == b"stopped"
    assert not (tmp_path / "resume-required.prom").exists()


def test_replacement_writer_cannot_acknowledge_resume(tmp_path: Path) -> None:
    pulse = tmp_path / "writer"
    with running_writer(tmp_path):
        with pytest.raises(RuntimeError):
            with writer_barrier(tmp_path):
                pulse.rename(tmp_path / "original")
                pulse.write_bytes(b"replacement")
    assert (tmp_path / "resume-required.prom").is_file()
    assert pulse.read_bytes() == b"replacement"
