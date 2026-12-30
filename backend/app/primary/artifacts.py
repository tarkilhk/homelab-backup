"""Private, temporary staging for one capture and independent component verification."""

from __future__ import annotations

import hashlib
import math
import os
import stat
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterator
from uuid import UUID, uuid4

from .base import ConsistencyMethod, PluginResult
from .sidecar import Sidecar

_DIRECTORY = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
Identity = tuple[int, int]


def _identity(info: os.stat_result) -> Identity:
    return info.st_dev, info.st_ino


def _before(deadline: float) -> None:
    if not math.isfinite(deadline) or time.monotonic() >= deadline:
        raise TimeoutError("Scratch deadline exceeded")


def _open_dir(stack: ExitStack, name: str, parent: int | None = None) -> int:
    fd = os.open(name, _DIRECTORY, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def _root(stack: ExitStack, root: Path) -> int:
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Expected an absolute root without traversal")
    fd = _open_dir(stack, "/")
    for part in root.parts[1:]:
        fd = _open_dir(stack, part, fd)
    return fd


def _parent(stack: ExitStack, base: int, member: str, *, create: bool = False) -> int:
    fd = base
    for part in member.split("/")[:-1]:
        if create:
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
                os.fsync(fd)
            except FileExistsError:
                pass
        fd = _open_dir(stack, part, fd)
        if os.fstat(fd).st_dev != os.fstat(base).st_dev:
            raise OSError("Unexpected nested filesystem")
    return fd


def _named(parent: int, name: str) -> os.stat_result:
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def _verify_file(parent: int, name: str, size: int, digest: str) -> None:
    fd = os.open(name, _READ, dir_fd=parent)
    try:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size != size
            or before.st_dev != os.fstat(parent).st_dev
        ):
            raise ValueError("Invalid file type, link count or size")
        actual = hashlib.sha256()
        remaining = size
        while remaining:
            chunk = os.read(fd, min(remaining, 1024 * 1024))
            if not chunk:
                raise ValueError("Truncated file")
            actual.update(chunk)
            remaining -= len(chunk)
        named = _named(parent, name)
        if (
            _identity(named) != _identity(before)
            or named.st_ctime_ns != before.st_ctime_ns
            or actual.hexdigest() != digest
        ):
            raise ValueError("File changed or digest does not match")
    finally:
        os.close(fd)


def _verify_bytes(parent: int, name: str, data: bytes) -> None:
    _verify_file(parent, name, len(data), hashlib.sha256(data).hexdigest())


def validate_backup_artifact(root: Path, expected: Sidecar) -> Path:
    """Validate both files against one independently authenticated manifest entry."""
    expected = Sidecar.model_validate(expected.model_dump())
    path = root / expected.member_path
    with ExitStack() as stack:
        base = _root(stack, root)
        parent = _parent(stack, base, expected.member_path)
        _verify_bytes(parent, path.name + ".meta.json", expected.model_dump_json().encode())
        _verify_file(parent, path.name, expected.size_bytes, expected.sha256)
        # Reopen the visible directory before handing the caller its local path.
        current = _root(stack, path.parent)
        if _identity(os.fstat(parent)) != _identity(os.fstat(current)):
            raise OSError("Artifact directory changed")
    return path


def _private(fd: int) -> None:
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError("Scratch must be private to its owner")


def _scratch(stack: ExitStack, root: Path, scratch_id: UUID) -> int:
    if not isinstance(scratch_id, UUID):
        raise TypeError("Invalid scratch identity")
    fd = _root(stack, root)
    _private(fd)
    marker = ".hb-scratch-id"
    data = str(scratch_id).encode()
    if _named(fd, marker).st_size == len(data) + 1:
        data += b"\n"
    _verify_bytes(fd, marker, data)
    return fd


def _unlink_owned(parent: int, name: str, identity: Identity) -> None:
    try:
        if _identity(_named(parent, name)) == identity:
            os.unlink(name, dir_fd=parent)
    except FileNotFoundError:
        pass


def _publish_file(
    parent: int, name: str, source_file: Path, deadline: float
) -> tuple[os.stat_result, int, str]:
    """Stream a local file into the staging directory while computing SHA-256 without RAM spikes."""
    _before(deadline)
    temporary = f".{uuid4()}.tmp"
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600, dir_fd=parent)
    identity = _identity(os.fstat(fd))
    digest = hashlib.sha256()
    total = 0
    try:
        with source_file.open("rb") as src:
            while True:
                _before(deadline)
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                view = memoryview(chunk)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("Incomplete scratch write")
                    view = view[written:]
                    total += written
        if total <= 0:
            raise ValueError("Expected nonempty file")
        os.fsync(fd)
        _before(deadline)
        if _identity(_named(parent, temporary)) != identity:
            raise OSError("Scratch temporary file changed")
        os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=parent, follow_symlinks=True)
        _unlink_owned(parent, temporary, identity)
        os.fsync(parent)
        published = _named(parent, name)
        if _identity(published) != identity:
            raise OSError("Scratch publication changed")
        return published, total, digest.hexdigest()
    except BaseException:
        _unlink_owned(parent, name, identity)
        raise
    finally:
        os.close(fd)
        _unlink_owned(parent, temporary, identity)


def _publish(parent: int, name: str, data: bytes, deadline: float) -> os.stat_result:
    """Link the fsynced descriptor without replacing a preexisting destination."""
    _before(deadline)
    temporary = f".{uuid4()}.tmp"
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600, dir_fd=parent)
    identity = _identity(os.fstat(fd))
    try:
        remaining = memoryview(data)
        while remaining:
            _before(deadline)
            written = os.write(fd, remaining[: 1024 * 1024])
            if written <= 0:
                raise OSError("Incomplete scratch write")
            remaining = remaining[written:]
        os.fsync(fd)
        _before(deadline)
        if _identity(_named(parent, temporary)) != identity:
            raise OSError("Scratch temporary file changed")
        os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=parent, follow_symlinks=True)
        _unlink_owned(parent, temporary, identity)
        os.fsync(parent)
        published = _named(parent, name)
        if _identity(published) != identity:
            raise OSError("Scratch publication changed")
        return published
    except BaseException:
        _unlink_owned(parent, name, identity)
        raise
    finally:
        os.close(fd)
        _unlink_owned(parent, temporary, identity)


@dataclass
class Stage:
    """One private capture directory, valid only inside staging()."""

    root: Path
    capture_id: UUID
    source_id: UUID
    scratch_id: UUID
    quota_bytes: int
    deadline: float
    _base: int
    _fd: int
    _used: int = 0
    _published: dict[str, os.stat_result] = field(default_factory=dict)
    _cut: tuple[datetime, ConsistencyMethod] | None = None

    def check(self) -> None:
        _before(self.deadline)
        with ExitStack() as stack:
            base = _scratch(stack, self.root.parent, self.scratch_id)
            if _identity(os.fstat(base)) != _identity(os.fstat(self._base)) or _identity(
                _named(base, self.root.name)
            ) != _identity(os.fstat(self._fd)):
                raise OSError("Scratch directory changed")
            _private(self._fd)
        directories = {str(parent) for name in self._published for parent in Path(name).parents}
        if self._check_tree(self._fd, Path(), directories) != len(self._published):
            raise OSError("Published member missing")

    def _check_tree(self, fd: int, prefix: Path, directories: set[str]) -> int:
        count = 0
        with os.scandir(fd) as entries:
            for entry in entries:
                _before(self.deadline)
                path = prefix / entry.name
                if str(path) in directories:
                    with ExitStack() as stack:
                        child = _open_dir(stack, entry.name, fd)
                        if os.fstat(child).st_dev != os.fstat(self._fd).st_dev:
                            raise OSError("Unexpected nested filesystem")
                        _private(child)
                        count += self._check_tree(child, path, directories)
                    continue
                recorded = self._published.get(str(path))
                actual = entry.stat(follow_symlinks=False)
                if (
                    recorded is None
                    or _identity(actual) != _identity(recorded)
                    or actual.st_ctime_ns != recorded.st_ctime_ns
                    or actual.st_size != recorded.st_size
                    or actual.st_nlink != 1
                ):
                    raise OSError("Unexpected or changed staging member")
                count += 1
        return count

    def _put(self, members: dict[str, bytes]) -> None:
        self.check()
        if not all(type(data) is bytes and data for data in members.values()):
            raise ValueError("Expected nonempty bytes")
        size = sum(map(len, members.values()))
        if size > self.quota_bytes - self._used:
            raise ValueError("Scratch quota exceeded")
        with ExitStack() as stack, ExitStack() as rollback:
            for member, data in members.items():
                parent = _parent(stack, self._fd, member, create=True)
                name = Path(member).name
                info = _publish(parent, name, data, self.deadline)
                rollback.callback(_unlink_owned, parent, name, _identity(info))
                self._published[member] = info
                rollback.callback(self._published.pop, member)
                _verify_bytes(parent, name, data)
            self.check()
            rollback.pop_all()
        self._used += size

    def write_manifest(self, data: bytes) -> None:
        self._put({"manifest.json": data})

    def write_recovery_manual(self, data: bytes) -> None:
        self._put({"RECOVERY.txt": data})

    def _put_file(
        self,
        member_path: str,
        source_file: Path,
        *,
        cut_time: datetime,
        consistency_method: ConsistencyMethod,
    ) -> PluginResult:
        self.check()
        file_size = source_file.stat().st_size
        if file_size <= 0:
            raise ValueError("Expected nonempty file")
        if file_size > self.quota_bytes - self._used:
            raise ValueError("Scratch quota exceeded")
        with ExitStack() as stack, ExitStack() as rollback:
            parent = _parent(stack, self._fd, member_path, create=True)
            name = Path(member_path).name
            info, size_bytes, sha256_hex = _publish_file(parent, name, source_file, self.deadline)
            rollback.callback(_unlink_owned, parent, name, _identity(info))
            self._published[member_path] = info
            rollback.callback(self._published.pop, member_path)
            _verify_file(parent, name, size_bytes, sha256_hex)

            sidecar = Sidecar(
                capture_id=self.capture_id,
                source_id=self.source_id,
                member_path=member_path,
                size_bytes=size_bytes,
                sha256=sha256_hex,
            )
            metadata = sidecar.model_dump_json().encode()
            if size_bytes + len(metadata) > self.quota_bytes - self._used:
                raise ValueError("Scratch quota exceeded")
            meta_parent = _parent(stack, self._fd, sidecar.metadata_path, create=True)
            meta_name = Path(sidecar.metadata_path).name
            meta_info = _publish(meta_parent, meta_name, metadata, self.deadline)
            rollback.callback(_unlink_owned, meta_parent, meta_name, _identity(meta_info))
            self._published[sidecar.metadata_path] = meta_info
            rollback.callback(self._published.pop, sidecar.metadata_path)
            _verify_bytes(meta_parent, meta_name, metadata)

            result = PluginResult(
                artifact_path=self.root / member_path,
                cut_time=cut_time,
                consistency_method=consistency_method,
                sidecar=sidecar,
            )
            cut = (cut_time, consistency_method)
            if self._cut is not None and self._cut != cut:
                raise ValueError("Components must share one consistent cut")
            self.check()
            rollback.pop_all()
        self._used += size_bytes + len(metadata)
        self._cut = cut
        return result


def write_backup_file(
    stage: Stage,
    member_path: str,
    source_file: Path,
    *,
    cut_time: datetime,
    consistency_method: ConsistencyMethod,
) -> PluginResult:
    """Stream one local file into staging and emit its canonical JSON sidecar."""
    return stage._put_file(
        member_path,
        source_file,
        cut_time=cut_time,
        consistency_method=consistency_method,
    )


def write_backup_bytes(
    stage: Stage,
    member_path: str,
    data: bytes,
    *,
    cut_time: datetime,
    consistency_method: ConsistencyMethod,
) -> PluginResult:
    """Stage one immutable binary component and its canonical JSON sidecar."""
    sidecar = Sidecar(
        capture_id=stage.capture_id,
        source_id=stage.source_id,
        member_path=member_path,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    result = PluginResult(
        artifact_path=stage.root / member_path,
        cut_time=cut_time,
        consistency_method=consistency_method,
        sidecar=sidecar,
    )
    cut = (cut_time, consistency_method)
    if stage._cut is not None and stage._cut != cut:
        raise ValueError("Components must share one consistent cut")
    metadata = sidecar.model_dump_json().encode()
    stage._put({member_path: data, sidecar.metadata_path: metadata})
    stage._cut = cut
    return result


def _owner(capture_id: UUID, fd: int) -> bytes:
    device, inode = _identity(os.fstat(fd))
    return f"{capture_id}:{device}:{inode}".encode()


def _clear(fd: int, deadline: float) -> None:
    with os.scandir(fd) as entries:
        for entry in entries:
            _before(deadline)
            if entry.is_dir(follow_symlinks=False):
                with ExitStack() as stack:
                    child = _open_dir(stack, entry.name, fd)
                    if os.fstat(child).st_dev != os.fstat(fd).st_dev:
                        raise OSError("Refusing cleanup across a filesystem boundary")
                    _clear(child, deadline)
                    if _identity(_named(fd, entry.name)) != _identity(os.fstat(child)):
                        raise OSError("Scratch cleanup directory changed")
                    os.rmdir(entry.name, dir_fd=fd)
            else:
                os.unlink(entry.name, dir_fd=fd)


def _discard(base: int, fd: int, capture_id: UUID) -> None:
    owner = f".{capture_id}.owner"
    _verify_bytes(base, owner, _owner(capture_id, fd))
    if _identity(_named(base, str(capture_id))) != _identity(os.fstat(fd)):
        raise OSError("Refusing to remove a substituted staging directory")
    _clear(fd, time.monotonic() + 30)
    if _identity(_named(base, str(capture_id))) != _identity(os.fstat(fd)):
        raise OSError("Scratch cleanup directory changed")
    os.rmdir(str(capture_id), dir_fd=base)
    os.unlink(owner, dir_fd=base)
    os.fsync(base)


def cleanup_abandoned(root: Path, *, scratch_id: UUID, capture_id: UUID) -> None:
    """After fencing the dead writer, reap only the recorded capture directory."""
    if not isinstance(capture_id, UUID):
        raise TypeError("Invalid capture identity")
    with ExitStack() as stack:
        base = _scratch(stack, root, scratch_id)
        fd = _open_dir(stack, str(capture_id), base)
        _private(fd)
        _discard(base, fd, capture_id)


@contextmanager
def staging(
    root: Path,
    *,
    scratch_id: UUID,
    capture_id: UUID,
    source_id: UUID,
    quota_bytes: int,
    deadline: float,
) -> Iterator[Stage]:
    """Create a fresh staging directory under a pre-provisioned scratch mount."""
    if not isinstance(capture_id, UUID) or not isinstance(source_id, UUID):
        raise TypeError("Invalid capture or source identity")
    if type(quota_bytes) is not int or quota_bytes <= 0:
        raise ValueError("Invalid scratch quota")
    _before(deadline)
    with ExitStack() as stack:
        base = _scratch(stack, root, scratch_id)
        name = str(capture_id)
        os.mkdir(name, 0o700, dir_fd=base)
        fd = _open_dir(stack, name, base)
        _private(fd)
        try:
            _publish(base, f".{name}.owner", _owner(capture_id, fd), deadline)
        except BaseException:
            if _identity(_named(base, name)) == _identity(os.fstat(fd)):
                os.rmdir(name, dir_fd=base)
            raise
        try:
            stage = Stage(
                root / name, capture_id, source_id, scratch_id, quota_bytes, deadline, base, fd
            )
            stage.check()
            yield stage
        finally:
            _discard(base, fd, capture_id)
