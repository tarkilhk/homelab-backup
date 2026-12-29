from contextlib import contextmanager
from uuid import uuid4

import pytest

from app.primary.billing import (
    IMAGES,
    Proof,
    capture,
    lab_plan,
    probe,
    prove_pair,
)
from app.primary.reader import extract


def test_billing_cut_roundtrip_and_missing_document(tmp_path, monkeypatch):
    marker = uuid4()
    (tmp_path / ".hb-scratch-id").write_text(str(marker))
    key = b"outside-kit"
    plan = lab_plan(key)
    private = tmp_path / "storage"
    private.mkdir()
    public = tmp_path / "logo"
    public.mkdir()
    (private / "document").write_bytes(b"external expectation")
    (public / "empty").mkdir()
    resumed = []

    @contextmanager
    def drain():
        yield
        resumed.append(True)

    monkeypatch.chdir(public)
    with capture(
        plan,
        tmp_path,
        marker,
        uuid4(),
        key,
        IMAGES,
        "local",
        drain,
        lambda: b"-- MySQL dump 10.13\nCREATE TABLE `clients` (id int);\nCREATE TABLE `documents` (id int);\nCREATE TABLE `invoices` (id int);\n-- Dump completed on 2026-01-01 00:00:00\n",
        lambda: (private, public),
        lambda: True,
    ) as (root, manifest):
        assert resumed
        assert manifest.key_versions == plan.key_versions

        def read(name, limit):
            return (root / name).read_bytes()

        restored = tmp_path / "recovered"
        extract(plan, read, restored, manifest.digest)
        assert b"external expectation" in (restored / "data/private.bin").read_bytes()
        with pytest.raises((ValueError, OSError)):
            extract(
                plan,
                lambda name, limit: b"" if name.endswith("private.bin") else read(name, limit),
                tmp_path / "bad",
                manifest.digest,
            )
        assert not (tmp_path / "bad").exists()


def test_cannot_skip_first_application_restore():
    ids = (uuid4(), uuid4())
    first, second = [Proof(i, uuid4(), True, True) for i in ids]
    prove_pair(ids, (first, second))
    for pair in [
        (second,),
        (second, second),
        (first, Proof(ids[1], first.destination, True, True)),
        (first, Proof(ids[1], second.destination, True, False)),
    ]:
        with pytest.raises(ValueError):
            prove_pair(ids, pair)


def test_probe_refuses_unknown_storage_key_or_image():
    plan = lab_plan(b"key")
    for key, images, disk in [
        (b"wrong", IMAGES, "local"),
        (b"key", IMAGES[::-1], "local"),
        (b"key", IMAGES, "s3"),
    ]:
        with pytest.raises(ValueError):
            probe(plan, key, images, disk)


@pytest.mark.parametrize("fault", ["pause", "resume", "dump", "unhealthy"])
def test_no_publication_on_unconfirmed_cut(tmp_path, fault):
    marker = uuid4()
    (tmp_path / ".hb-scratch-id").write_text(str(marker))

    @contextmanager
    def drain():
        if fault == "pause":
            raise ValueError("No writer fence")
        yield
        if fault == "resume":
            raise ValueError("Failed to resume")

    (tmp_path / "p").mkdir()
    (tmp_path / "q").mkdir()
    checks = iter([True, fault != "unhealthy"])
    data = b"-- MySQL dump 10.13\nCREATE TABLE `clients` (id int);\nCREATE TABLE `documents` (id int);\nCREATE TABLE `invoices` (id int);\n-- Dump completed on 2026-01-01 00:00:00\n"
    cid = uuid4()
    with pytest.raises(ValueError):
        with capture(
            lab_plan(b"key"),
            tmp_path,
            marker,
            cid,
            b"key",
            IMAGES,
            "local",
            drain,
            lambda: data if fault != "dump" else data[:-10],
            lambda: (tmp_path / "p", tmp_path / "q"),
            lambda: next(checks),
        ):
            pytest.fail("Cannot publish")
    assert not (tmp_path / str(cid)).exists()


def test_mismatched_bill_files_rejected_even_with_valid_sidecars(tmp_path, monkeypatch):
    from contextlib import nullcontext

    from app.primary.billing import files

    marker = uuid4()
    (tmp_path / ".hb-scratch-id").write_text(str(marker))
    private = tmp_path / "private"
    public = tmp_path / "public"
    private.mkdir()
    public.mkdir()
    doc = private / "document"
    doc.write_bytes(b"first")
    earlier = files.pack(private, public)
    doc.write_bytes(b"later")
    newer = files.pack(private, public)
    monkeypatch.setattr(files, "pack", lambda *_: (earlier[0], newer[1], newer[2]))
    plan = lab_plan(b"key")
    with capture(
        plan,
        tmp_path,
        marker,
        uuid4(),
        b"key",
        IMAGES,
        "local",
        nullcontext,
        lambda: b"-- MySQL dump 10.13\nCREATE TABLE `clients` (id int);\nCREATE TABLE `documents` (id int);\nCREATE TABLE `invoices` (id int);\n-- Dump completed on 2026-01-01 00:00:00\n",
        lambda: (private, public),
        lambda: True,
    ) as (root, m):
        with pytest.raises(ValueError, match="inventory mismatch"):
            extract(
                plan, lambda name, limit: (root / name).read_bytes(), tmp_path / "bad", m.digest
            )
    assert not (tmp_path / "bad").exists()
