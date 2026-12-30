"""Pinned restic access for capture, readback and verification."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import time
from io import BytesIO
from pathlib import Path

PINNED_RESTIC_VERSION = "0.16.4"
PINNED_RESTIC_SHA256 = "9b3220dcd4b60ed28e65f4c82641a4411835f4edb8071646aa06b931f3ff092e"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_OUTPUT_BYTES = 1_048_576
_MAX_SNAPSHOT_LIST_BYTES = 16 * 1024 * 1024
_MAX_STDERR_BYTES = 65_536

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_REMOTE_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:=/-]{0,127}$")


def _validate_tag(tag: str) -> str:
    if not isinstance(tag, str) or not _TAG_RE.fullmatch(tag):
        raise StoreError("Invalid restic snapshot tag")
    return tag


class StoreError(RuntimeError):
    """Redacted error raised by the restic repository adapter."""


class RepositoryKeyRejected(StoreError):
    """The pinned reader found no key matching the supplied credential."""


class InvalidMember(StoreError):
    """The authenticated tree conclusively rules out this member."""


def _validate_hex64(value: str, label: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise StoreError(f"Invalid {label}: expected 64 lowercase hex characters")
    return value


def _validate_member(member: str) -> str:
    if not isinstance(member, str) or not member:
        raise StoreError("Invalid member path: must be non-empty")
    if (
        member.startswith("/")
        or member.endswith("/")
        or "\\" in member
        or "\x00" in member
        or any(ord(ch) < 32 for ch in member)
    ):
        raise StoreError("Invalid member path")
    parts = member.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise StoreError("Invalid member path")
    return member


def _validate_password_file(password_file: Path) -> Path:
    if not isinstance(password_file, Path):
        raise StoreError("password_file must be a Path")
    resolved = password_file.resolve()
    if not resolved.is_file():
        raise StoreError("Password file is missing or not a regular file")
    try:
        content = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise StoreError("Password file could not be read") from exc
    if not content.strip():
        raise StoreError("Password file is empty")
    return resolved


def _scrubbed_env() -> dict[str, str]:
    return {"LC_ALL": "C", "TMPDIR": tempfile.gettempdir()}


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def _run_subprocess(
    argv: list[str],
    *,
    timeout_seconds: float,
    max_stdout_bytes: int,
    max_stderr_bytes: int = _MAX_STDERR_BYTES,
    cwd: Path | None = None,
    lease_fd: int | None = None,
) -> tuple[int, bytes, bytes]:
    deadline = time.monotonic() + timeout_seconds
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd) if cwd is not None else None,
            env=_scrubbed_env(),
            start_new_session=True,
            # A surviving publisher keeps the job locked even if its owner is killed.
            pass_fds=() if lease_fd is None else (lease_fd,),
        )
    except OSError as exc:
        raise StoreError("Failed to start restic") from exc

    assert proc.stdout is not None and proc.stderr is not None
    stdout_fd = proc.stdout.fileno()
    stderr_fd = proc.stderr.fileno()
    os.set_blocking(stdout_fd, False)
    os.set_blocking(stderr_fd, False)

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    selector = selectors.DefaultSelector()
    selector.register(stdout_fd, selectors.EVENT_READ, "stdout")
    selector.register(stderr_fd, selectors.EVENT_READ, "stderr")

    timed_out = False
    stdout_overflow = False
    stderr_overflow = False

    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _kill_process_group(proc)
                break
            for key, _ in selector.select(timeout=min(remaining, 0.2)):
                fd = key.fileobj
                assert isinstance(fd, int)
                try:
                    chunk = os.read(fd, 65_536)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(fd)
                    continue
                if key.data == "stdout":
                    stdout_buf.extend(chunk)
                    if len(stdout_buf) > max_stdout_bytes:
                        stdout_overflow = True
                        _kill_process_group(proc)
                        break
                else:
                    stderr_buf.extend(chunk)
                    if len(stderr_buf) > max_stderr_bytes:
                        stderr_overflow = True
                        _kill_process_group(proc)
                        break
            if stdout_overflow or stderr_overflow:
                break

        if timed_out or stdout_overflow or stderr_overflow:
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                _kill_process_group(proc)
                proc.wait(timeout=5.0)
        else:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_process_group(proc)
                proc.wait(timeout=5.0)
    finally:
        selector.close()
        proc.stdout.close()
        proc.stderr.close()

    if timed_out:
        raise StoreError("restic command timed out")
    if stdout_overflow:
        raise StoreError("restic stdout exceeded output limit")
    if stderr_overflow:
        raise StoreError("restic stderr exceeded output limit")

    return proc.returncode, bytes(stdout_buf), bytes(stderr_buf)


def _verify_binary(binary: Path) -> Path:
    resolved = binary.resolve(strict=True)
    with resolved.open("rb") as fh:
        if not hmac.compare_digest(
            hashlib.file_digest(fh, "sha256").hexdigest(), PINNED_RESTIC_SHA256
        ):
            raise StoreError("Pinned restic binary sha256 mismatch")
    return resolved


def _local(path: Path) -> Path:
    if not path.is_absolute() or _REMOTE_SCHEME_RE.match(str(path)):
        raise StoreError("Expected local repository")
    return path.resolve()


class Store:
    """Only local pilot operations. No prune, forget or remote credentials."""

    def __init__(self, path: Path, password_file: Path, repository_id: str, binary: Path) -> None:
        self._binary = _verify_binary(binary)
        self._password_file = _validate_password_file(password_file)
        self._path = _local(path)
        self.repository_id = _validate_hex64(repository_id, "repository_id")
        self.check_identity()

    def _run(
        self,
        args: list[str],
        *,
        quiet: bool = True,
        no_lock: bool = False,
        cwd: Path | None = None,
        max_stdout_bytes: int | None = None,
        lease_fd: int | None = None,
    ) -> bytes:
        cmd: list[str] = [str(self._binary), "--no-cache"]
        if quiet:
            cmd.append("-q")
        if no_lock:
            cmd.append("--no-lock")
        cmd.extend(["-r", f"local:{self._path}"])
        cmd.extend(["-p", str(self._password_file)])
        cmd.extend(args)

        rc, stdout, stderr = _run_subprocess(
            cmd,
            timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
            max_stdout_bytes=(
                DEFAULT_MAX_OUTPUT_BYTES if max_stdout_bytes is None else max_stdout_bytes
            ),
            cwd=cwd,
            lease_fd=lease_fd,
        )
        if rc != 0:
            if stderr.strip() == b"Fatal: wrong password or no key found":
                raise RepositoryKeyRejected("Repository key rejected")
            raise StoreError(f"restic {args[0]} failed (exit {rc})")
        return stdout

    def check_identity(self) -> None:
        raw = self._run(["cat", "config"], no_lock=True)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StoreError("Invalid repository config JSON") from exc
        actual_id = payload.get("id") if isinstance(payload, dict) else None
        if not isinstance(actual_id, str) or not _HEX64_RE.fullmatch(actual_id):
            raise StoreError("Repository config missing valid id")
        if not hmac.compare_digest(actual_id, self.repository_id):
            raise StoreError("Repository identity mismatch")

    def snapshots(self) -> list[str]:
        # Enumerate object IDs only. Each snapshot is authenticated on read.
        raw = self._run(
            ["list", "snapshots"], no_lock=True, max_stdout_bytes=_MAX_SNAPSHOT_LIST_BYTES
        )
        return [
            _validate_hex64(line.removesuffix(b"\n").decode("ascii", "replace"), "snapshot ID")
            for line in BytesIO(raw)
        ]

    @classmethod
    def initialize(cls, path: Path, password_file: Path, binary: Path) -> Store:
        repo = _local(path)
        repo.mkdir(mode=0o700)
        rc, stdout, _ = _run_subprocess(
            [
                str(_verify_binary(binary)),
                "--no-cache",
                "-q",
                "-r",
                f"local:{repo}",
                "-p",
                str(_validate_password_file(password_file)),
                "init",
                "--json",
            ],
            timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
            max_stdout_bytes=DEFAULT_MAX_OUTPUT_BYTES,
        )
        if rc:
            raise StoreError("restic initialization failed")
        repo_id = json.loads(stdout)["id"]
        return cls(repo, password_file, repo_id, binary)

    def commit(self, root: Path, *, lease_fd: int, tags: tuple[str, ...] = ()) -> str:
        if not isinstance(root, Path):
            raise StoreError("commit root must be a Path")
        resolved_root = root.resolve()
        if not resolved_root.is_dir():
            raise StoreError("commit root directory does not exist")
        args: list[str] = ["backup", "--json"]
        for tag in tags:
            args.extend(["--tag", _validate_tag(tag)])
        args.extend(["--", "."])
        raw = self._run(args, cwd=resolved_root, lease_fd=lease_fd)
        snapshot_id: str | None = None
        for line in raw.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("message_type") == "summary":
                candidate = msg.get("snapshot_id")
                if isinstance(candidate, str):
                    snapshot_id = candidate
        if snapshot_id is None or not _HEX64_RE.fullmatch(snapshot_id):
            raise StoreError("restic backup did not emit a valid snapshot_id")
        return snapshot_id

    def snapshot_tags(self, snapshot_id: str) -> list[str]:
        snap = _validate_hex64(snapshot_id, "snapshot_id")
        raw = self._run(["snapshots", "--json", "--", snap], no_lock=True)
        try:
            items = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StoreError("Invalid restic snapshots JSON output") from exc
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise StoreError("Unexpected snapshot metadata")
        tags = items[0].get("tags")
        if tags is None:
            return []
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            raise StoreError("Invalid snapshot tags")
        return list(tags)

    def read(self, snapshot_id: str, member: str, limit: int) -> bytes:
        snap = _validate_hex64(snapshot_id, "snapshot_id")
        rel_member = _validate_member(member)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise StoreError("read limit must be a non-negative integer")
        abs_member = f"/{rel_member}"

        # Confirm exact regular file before dumping so directories cannot dump as tar archives.
        ls_raw = self._run(["ls", "--json", "--", snap, abs_member], no_lock=True)
        matched_node: dict[str, object] | None = None
        for line in ls_raw.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as exc:
                raise StoreError("Invalid restic ls JSON output") from exc
            if (
                isinstance(entry, dict)
                and entry.get("struct_type") == "node"
                and entry.get("path") == abs_member
            ):
                matched_node = entry
                break
        if matched_node is None:
            raise InvalidMember(f"Snapshot member not found: {rel_member}")
        if matched_node.get("type") != "file":
            raise InvalidMember(f"Snapshot member is not a regular file: {rel_member}")
        node_size = matched_node.get("size")
        if isinstance(node_size, int) and node_size > limit:
            raise InvalidMember("Snapshot member exceeds read limit")

        return self._run(
            ["dump", "--", snap, abs_member],
            no_lock=True,
            max_stdout_bytes=limit,
        )
