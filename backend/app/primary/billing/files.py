"""Invoice Ninja assets under a caller-owned writer barrier.

Streams hold uncompressed regular files in sorted member order. Both headers
bind the same inventory. Directory entries have no payload and no stored
permissions, links or executable extraction rules.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import Field

from ..manifest import MAX_BYTES, Contract, Digest

_ROOTS = ("private", "public")
_MAX_MEMBERS = 16_384
_MAX_INVENTORY = 4 * 1024 * 1024
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class _File(Contract):
    size: int = Field(ge=0, le=MAX_BYTES)
    sha256: Digest


class _Inventory(Contract):
    version: Literal[1]
    members: dict[str, _File | None] = Field(max_length=_MAX_MEMBERS)


def _header(domain: str, inventory: bytes) -> bytes:
    return f"HBFILES1 {domain} {hashlib.sha256(inventory).hexdigest()}\n".encode()


def _check(name: str) -> None:
    parts = name.split("/")
    if (
        parts[0] not in _ROOTS
        or len(parts) > 48
        or len(name.encode()) > 1024
        or not name.isprintable()
        or "\\" in name
        or ":" in name
        or any(p in {"", ".", ".."} or len(p.encode()) > 255 for p in parts)
    ):
        raise ValueError("Unsafe billing member")


@contextmanager
def _directory(path: Path, base: int | None = None) -> Iterator[int]:
    if path.is_absolute() != (base is None) or ".." in path.parts:
        raise ValueError("Invalid billing directory")
    with ExitStack() as stack:
        fd = base
        for part in path.parts:
            fd = os.open(part, _DIR, dir_fd=fd)
            stack.callback(os.close, fd)
        assert fd is not None
        yield fd


class _Stamp(NamedTuple):
    device: int
    inode: int
    mode: int
    links: int
    size: int
    mtime_ns: int
    ctime_ns: int


def _stamp(info: os.stat_result) -> _Stamp:
    return _Stamp(
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _scan(roots: dict[str, Path]) -> dict[str, _Stamp]:
    found: dict[str, _Stamp] = {}
    dirs: set[tuple[int, int]] = set()
    total = 0

    def walk(fd: int, name: str) -> None:
        nonlocal total
        info = os.fstat(fd)
        identity = (info.st_dev, info.st_ino)
        if identity in dirs:
            raise ValueError("Overlapping billing roots")
        dirs.add(identity)
        found[name] = _stamp(info)
        with os.scandir(fd) as entries:
            for entry in entries:
                member = name + "/" + entry.name
                _check(member)
                if len(found) >= _MAX_MEMBERS:
                    raise ValueError("Too many billing members")
                item = entry.stat(follow_symlinks=False)
                if item.st_dev != info.st_dev:
                    raise ValueError("Nested storage is unsupported")
                if stat.S_ISDIR(item.st_mode):
                    with _directory(Path(entry.name), fd) as child:
                        if _stamp(os.fstat(child)) != _stamp(item):
                            raise ValueError("Billing directory changed")
                        walk(child, member)
                elif stat.S_ISREG(item.st_mode) and item.st_nlink == 1:
                    total += item.st_size
                    if total > MAX_BYTES:
                        raise ValueError("Billing files exceed byte budget")
                    found[member] = _stamp(item)
                else:
                    raise ValueError("Unsupported billing file type")

    for domain, root in roots.items():
        with _directory(root) as fd:
            walk(fd, domain)
    return found


def pack(private: Path, public: Path) -> tuple[bytes, bytes, bytes]:
    roots = {"private": private, "public": public}
    initial = _scan(roots)
    streams = {name: bytearray() for name in roots}
    members: dict[str, _File | None] = {}
    for name, stamp in sorted(initial.items()):
        if stat.S_ISDIR(stamp.mode):
            members[name] = None
            continue
        domain, relative = name.split("/", 1)
        path = roots[domain] / relative
        stream = streams[domain]
        start = len(stream)
        with _directory(path.parent) as parent:
            fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
            try:
                info = os.fstat(fd)
                if _stamp(info) != stamp:
                    raise ValueError("Billing file changed before capture")
                remaining = info.st_size
                while remaining:
                    chunk = os.read(fd, min(remaining, 1024 * 1024))
                    if not chunk:
                        raise ValueError("Truncated billing file")
                    stream.extend(chunk)
                    remaining -= len(chunk)
                # Coarse filesystem timestamps can hide a same-size rewrite.
                os.lseek(fd, 0, os.SEEK_SET)
                cursor = start
                while cursor < len(stream):
                    chunk = os.read(fd, min(len(stream) - cursor, 1024 * 1024))
                    if not chunk or chunk != stream[cursor : cursor + len(chunk)]:
                        raise ValueError("Billing content changed during capture")
                    cursor += len(chunk)
                if _stamp(os.fstat(fd)) != stamp:
                    raise ValueError("Billing file changed during capture")
            finally:
                os.close(fd)
        members[name] = _File(
            size=info.st_size, sha256=hashlib.sha256(memoryview(stream)[start:]).hexdigest()
        )
    if _scan(roots) != initial:
        raise ValueError("Billing tree changed during capture")
    inventory = _Inventory(version=1, members=members).encode()
    headers = {name: _header(name, inventory) for name in roots}
    total = sum(len(headers[name]) + len(streams[name]) for name in roots)
    if len(inventory) > _MAX_INVENTORY or total + len(inventory) > MAX_BYTES:
        raise ValueError("Billing bundle exceeds byte budget")
    return headers["private"] + streams["private"], headers["public"] + streams["public"], inventory


def _decode(private: bytes, public: bytes, inventory: bytes) -> dict[str, memoryview | None]:
    blobs = (private, public, inventory)
    if (
        not all(type(data) is bytes for data in blobs)
        or len(inventory) > _MAX_INVENTORY
        or sum(map(len, blobs)) > MAX_BYTES
    ):
        raise ValueError("Invalid billing bundle or byte budget")
    streams = {}
    for domain, data in zip(_ROOTS, (private, public), strict=True):
        header = _header(domain, inventory)
        if not data.startswith(header):
            raise ValueError("Billing inventory mismatch")
        streams[domain] = memoryview(data)[len(header) :]
    index = _Inventory.model_validate_json(inventory)
    if index.encode() != inventory or any(
        root not in index.members or index.members[root] is not None for root in _ROOTS
    ):
        raise ValueError("Invalid billing inventory")
    files: dict[str, memoryview | None] = {}
    for name, entry in sorted(index.members.items()):
        _check(name)
        if name not in _ROOTS:
            parent = name.rsplit("/", 1)[0]
            if parent not in files or files[parent] is not None:
                raise ValueError("Missing billing directory")
        if entry is None:
            files[name] = None
            continue
        domain = name.split("/", 1)[0]
        payload = streams[domain][: entry.size]
        if len(payload) != entry.size or hashlib.sha256(payload).hexdigest() != entry.sha256:
            raise ValueError("Billing payload mismatch")
        files[name] = payload
        streams[domain] = streams[domain][entry.size :]
    if any(streams.values()):
        raise ValueError("Unlisted billing payload")
    return files


def validate(private: bytes, public: bytes, inventory: bytes) -> None:
    _decode(private, public, inventory)


def extract_one(private: bytes, public: bytes, inventory: bytes, member: str) -> bytes:
    file = _decode(private, public, inventory).get(member)
    if file is None:
        raise ValueError("Expected an inventory file")
    return bytes(file)


def unpack(private: bytes, public: bytes, inventory: bytes, destination: Path) -> None:
    files = _decode(private, public, inventory)
    if destination.name in {"", ".."}:
        raise ValueError("Invalid billing destination")
    with _directory(destination.parent) as parent:
        os.mkdir(destination.name, 0o700, dir_fd=parent)
        owned = os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
        try:
            with _directory(Path(destination.name), parent) as root:
                if not os.path.samestat(owned, os.fstat(root)):
                    raise OSError("Billing destination changed")
                for member, data in files.items():
                    path = Path(member)
                    with _directory(path.parent, root) as folder:
                        if data is None:
                            os.mkdir(path.name, 0o700, dir_fd=folder)
                        else:
                            fd = os.open(
                                path.name,
                                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                0o600,
                                dir_fd=folder,
                            )
                            with os.fdopen(fd, "wb") as output:
                                output.write(data)
                                output.flush()
                                os.fsync(fd)
                with _directory(destination) as visible:
                    if not os.path.samestat(owned, os.fstat(visible)):
                        raise OSError("Billing destination changed")
        except BaseException:
            try:
                if os.path.samestat(
                    owned, os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
                ):
                    shutil.rmtree(destination.name, dir_fd=parent)
            except FileNotFoundError:
                pass
            raise
