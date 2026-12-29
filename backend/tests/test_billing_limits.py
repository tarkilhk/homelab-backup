"""Exercise the billing cut with real-sized inputs and disposable private staging."""

import errno
import os
from contextlib import contextmanager
from uuid import uuid4

import pytest

from app.primary.billing import IMAGES, capture, files, lab_plan

MIB = 1024 * 1024


def _dump(size):
    prefix = (
        b"-- MySQL dump 10.13\n"
        b"CREATE TABLE `clients` (id int);\n"
        b"CREATE TABLE `documents` (id int);\n"
        b"CREATE TABLE `invoices` (id int);\n-- "
    )
    end = b"\n-- Dump completed on 2026-01-01 00:00:00\n"
    return prefix.ljust(size - len(end)) + end


@contextmanager
def _capture(tmp_path, sql):
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700, exist_ok=True)
    marker = uuid4()
    identity = scratch / ".hb-scratch-id"
    identity.write_text(str(marker))
    roots = tmp_path / "private", tmp_path / "public"
    for root in roots:
        root.mkdir(exist_ok=True)
    events = []

    @contextmanager
    def drain():
        events.append("paused")
        try:
            yield
        finally:
            events.append("resumed")

    key = b"fixture"
    try:
        with capture(
            lab_plan(key),
            scratch,
            marker,
            uuid4(),
            key,
            IMAGES,
            "local",
            drain,
            lambda: sql,
            lambda: roots,
            lambda: True,
        ) as result:
            assert events == ["paused", "resumed"]
            yield result
    finally:
        assert events == ["paused", "resumed"]
        assert list(scratch.iterdir()) == [identity]


def test_sql_limit(tmp_path):
    with _capture(tmp_path, _dump(64 * MIB)) as (root, _):
        assert (root / "data/database.sql").stat().st_size == 64 * MIB


def test_sql_one_byte_over(tmp_path):
    with pytest.raises(ValueError, match="database dump"):
        with _capture(tmp_path, _dump(64 * MIB + 1)):
            pytest.fail("Oversized SQL reached publication")


@pytest.mark.parametrize("extra", [0, 1])
def test_combined_limit_includes_headers_and_inventory(tmp_path, extra):
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir()
    public.mkdir()
    with (private / "document").open("wb") as document:
        document.truncate(64 * MIB)
    packed_bytes = sum(map(len, files.pack(private, public)))
    sql = _dump(128 * MIB - packed_bytes + extra)
    if extra:
        with pytest.raises(ValueError, match="Combined billing bundle"):
            with _capture(tmp_path, sql):
                pytest.fail("Oversized bundle reached publication")
    else:
        with _capture(tmp_path, sql) as (_, manifest):
            assert sum(member.size_bytes for member in manifest.members) == 128 * MIB


def test_disk_full_after_partial_private_write(tmp_path, monkeypatch):
    write = os.write
    header = b"HBFILES1 private "
    partial = None
    with open("/dev/full", "wb", buffering=0) as full:

        def interrupt(fd, data):
            nonlocal partial
            if fd == partial:
                return write(full.fileno(), data)
            if data[: len(header)] == header:
                # Persist a real prefix, then let the kernel fail the retry.
                partial = fd
                return write(fd, header)
            return write(fd, data)

        monkeypatch.setattr(os, "write", interrupt)
        with pytest.raises(OSError) as error:
            with _capture(tmp_path, _dump(1024)):
                pytest.fail("Incomplete bundle reached publication")
        assert error.value.errno == errno.ENOSPC
