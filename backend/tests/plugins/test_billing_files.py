"""Synthetic storage roots and independent expectations for the billing file components."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from app.primary.billing.files import extract_one, pack, unpack, validate


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    private, public = tmp_path / "attachments", tmp_path / "logos"
    (private / "client 42" / "empty").mkdir(parents=True)
    (private / "client 42" / "résumé.pdf").write_bytes(b"\xff%PDF\x00")
    (private / "client 42" / "zero").touch()
    (public / "company").mkdir(parents=True)
    (public / "company" / "logo.png").write_bytes(b"fixture logo")
    return private, public


def test_portable_deterministic_files_and_inventory(
    roots: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = pack(*roots)
    validate(*bundle)
    assert all(type(data) is bytes and data for data in bundle)
    assert os.fsencode(tmp_path) not in bundle[2]
    assert "private/client 42/résumé.pdf" in json.loads(bundle[2])["members"]
    assert extract_one(*bundle, "private/client 42/résumé.pdf") == b"\xff%PDF\x00"
    assert extract_one(*bundle, "public/company/logo.png") == b"fixture logo"
    assert extract_one(*bundle, "private/client 42/zero") == b""
    monkeypatch.chdir(roots[1])
    destination = tmp_path / "another-host"
    unpack(*bundle, destination)
    document = destination / "private/client 42/résumé.pdf"
    assert document.read_bytes() == b"\xff%PDF\x00"
    assert (destination / "private/client 42/empty").is_dir()
    assert (destination / "public/company/logo.png").read_bytes() == b"fixture logo"
    assert document.stat().st_mode & 0o777 == 0o600
    assert document.parent.stat().st_mode & 0o777 == 0o700
    assert pack(destination / "private", destination / "public") == bundle


def test_empty_required_roots(tmp_path: Path) -> None:
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir()
    public.mkdir()
    destination = tmp_path / "recovered"
    unpack(*pack(private, public), destination)
    assert (destination / "private").is_dir()
    assert (destination / "public").is_dir()
    private.rmdir()
    with pytest.raises((OSError, ValueError)):
        pack(private, public)


@pytest.mark.parametrize(
    "kind", ["file-link", "dir-link", "hard-link", "fifo", "root-link", "overlap", "unsafe-name"]
)
def test_pack_rejects_unsafe_tree(roots: tuple[Path, Path], tmp_path: Path, kind: str) -> None:
    private, public = roots
    path = private / "other"
    if kind == "file-link":
        path.symlink_to(public / "company/logo.png")
    elif kind == "dir-link":
        path.symlink_to(public, target_is_directory=True)
    elif kind == "hard-link":
        os.link(public / "company/logo.png", path)
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "root-link":
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path, target_is_directory=True)
        public = alias / public.name
    elif kind == "overlap":
        public = private / "client 42"
    else:
        (private / "..\\other").touch()
    with pytest.raises((OSError, ValueError)):
        pack(private, public)


@pytest.mark.parametrize(
    "change", ["rewrite", "addition", "deletion", "replacement", "racing-link"]
)
def test_upload_during_read_aborts_capture(
    roots: tuple[Path, Path], change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    private, public = roots
    doc = private / "client 42/résumé.pdf"
    original = os.read

    def race(fd: int, size: int) -> bytes:
        data = original(fd, size)
        monkeypatch.setattr(os, "read", original)
        if change == "rewrite":
            doc.write_bytes(b"!" * len(data))
        elif change == "addition":
            (private / "new").touch()
        elif change == "deletion":
            doc.unlink()
        elif change == "replacement":
            doc.rename(private / "old")
            doc.write_bytes(data)
        else:
            victim = public / "company/logo.png"
            victim.unlink()
            victim.symlink_to(doc)
        return data

    monkeypatch.setattr(os, "read", race)
    with pytest.raises((OSError, ValueError)):
        pack(private, public)


def test_rejects_mixed_stale_corrupt_and_trailing_data(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    private, public, index = pack(*roots)
    logo = roots[1] / "company/logo.png"
    logo.write_bytes(b"changed logo")
    _, public_b, index_b = pack(*roots)
    destination = tmp_path / "restore"
    for bundle in [
        (public, private, index),
        (private, public_b, index),
        (private, public_b, index_b),
        (private, public, index_b),
        (private[:-1], public, index),
        (private + b"x", public, index),
        (private, public[:-1] + b"X", index),
        (private, public, index + b" "),
    ]:
        with pytest.raises(ValueError):
            validate(*bundle)
        with pytest.raises(ValueError):
            extract_one(*bundle, "private/client 42/résumé.pdf")
        with pytest.raises(ValueError):
            unpack(*bundle, destination)
        assert not destination.exists()


@pytest.mark.parametrize(
    "name",
    [
        "../other",
        "/tmp/other",
        "public/..",
        "private/./foo",
        "private//foo",
        "private/a\\b",
        "private/missing/file",
        "private/x\x00",
        "private/a:b",
        "private/" + "x" * 256,
    ],
)
def test_untrusted_inventory_cannot_authorize_unsafe_paths(name: str, tmp_path: Path) -> None:
    inventory = json.dumps(
        {"version": 1, "members": {"private": None, "public": None, name: None}},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    digest = hashlib.sha256(inventory).hexdigest()
    destination = tmp_path / "destination"
    with pytest.raises(ValueError):
        unpack(
            f"HBFILES1 private {digest}\n".encode(),
            f"HBFILES1 public {digest}\n".encode(),
            inventory,
            destination,
        )
    assert not destination.exists()


def test_never_overwrites_or_follows_destination(roots: tuple[Path, Path], tmp_path: Path) -> None:
    bundle = pack(*roots)
    prior = tmp_path / "prior"
    prior.mkdir()
    (prior / "document").write_bytes(b"untouched")
    alias = tmp_path / "alias"
    alias.symlink_to(prior, target_is_directory=True)
    for destination in [prior, alias, alias / "new", tmp_path / ".." / "foreign"]:
        with pytest.raises((OSError, ValueError)):
            unpack(*bundle, destination)
    assert (prior / "document").read_bytes() == b"untouched"
    assert not (prior / "new").exists()
    for path in ["private/client 42", "private/missing", "private/client 42/../zero", "public"]:
        with pytest.raises(ValueError):
            extract_one(*bundle, path)


def test_restore_failure_cleans_partial_tree(
    roots: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "fresh"
    bundle = pack(*roots)
    mkdir = os.mkdir

    def fail(name: str, mode: int, *, dir_fd: int) -> None:
        if name == "public":
            assert (destination / "private/client 42/résumé.pdf").exists()
            raise OSError("out of space")
        mkdir(name, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", fail)
    with pytest.raises(OSError, match="out of space"):
        unpack(*bundle, destination)
    assert not destination.exists()


def test_bounds_include_both_streams_and_inventory(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.primary.billing import files

    bundle = pack(*roots)
    monkeypatch.setattr(files, "MAX_BYTES", sum(map(len, bundle)) - 1)
    with pytest.raises(ValueError):
        pack(*roots)
    with pytest.raises(ValueError):
        validate(*bundle)
    sparse = roots[1] / "large"
    with sparse.open("wb") as stream:
        stream.truncate(files.MAX_BYTES)
    with pytest.raises(ValueError):
        pack(*roots)


@pytest.mark.parametrize(
    "inventory",
    [
        b'{"members":{"private":null,"private":null,"public":null},"version":1}',
        b'{"members":{"private":null},"version":1}',
        b'{"members":{"private":null,"public":null},"version":2}',
        b'{"members":{"private":null,"public":null},"version":1,"shell":"unsupported"}',
        b'{"members":{"private":null,"public":null},"version":1}\n',
        b'{"members":{"private":null,"public":null,"public/alias":{"link":"../x"}},"version":1}',
        b"not JSON",
    ],
)
def test_malformed_inventory_with_matching_stream_headers(inventory: bytes) -> None:
    digest = hashlib.sha256(inventory).hexdigest()
    with pytest.raises(ValueError):
        validate(
            f"HBFILES1 private {digest}\n".encode(),
            f"HBFILES1 public {digest}\n".encode(),
            inventory,
        )


def test_storage_flush_error_does_not_leave_restore(
    roots: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "restore"
    bundle = pack(*roots)

    def fail(fd: int) -> None:
        raise OSError("storage unavailable")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="storage unavailable"):
        unpack(*bundle, destination)
    assert not destination.exists()
