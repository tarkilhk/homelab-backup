"""Exercise the upper bound with real restic and a lost publication reply."""

import hashlib
import json
import os
import secrets
from dataclasses import replace
from pathlib import Path
from time import monotonic

import pytest
from sqlalchemy.orm import Session

from app.models import TargetRun
from app.primary.billing import files
from app.primary.reader import restore
from app.primary.restic import Store
from tests.test_billing_limits import MIB, _dump
from tests.test_primary import Source, setup


@pytest.mark.skipif(not os.getenv("HB_RESTIC_BINARY"), reason="Requires pinned local restic")
def test_reconcile_full_size_encrypted_cut(tmp_path, monkeypatch):
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    password = tmp_path / "repo.key"
    password.touch(mode=0o600)
    password.write_text(secrets.token_hex(32))
    repo = tmp_path / "repo"
    store = Store.initialize(repo, password, binary)
    source = Source(tmp_path)
    original = source.private / "attachment"
    original.write_bytes(os.urandom(64 * MIB))
    expected = hashlib.sha256(original.read_bytes()).digest()
    sql_size = 128 * MIB - sum(map(len, files.pack(*source.files())))
    source.dump = lambda: _dump(sql_size)
    key = secrets.token_bytes(32)
    pilot = setup(tmp_path, store, source, key)
    commit = store.commit

    def lost(root, *, lease_fd):
        commit(root, lease_fd=lease_fd)
        raise TimeoutError

    monkeypatch.setattr(store, "commit", lost)
    start = monotonic()
    assert pilot.tick()["results"][0]["status"] == "failed"
    (sid,) = store.snapshots()
    reopened = Store(repo, password, store.repository_id, binary)
    assert replace(pilot, store=reopened).tick()["results"][0]["status"] == "success"
    assert reopened.snapshots() == [sid] and source.count == 1
    with Session(pilot.engine) as db:
        row = db.query(TargetRun).filter_by(status="success").one()
        assert row.artifact_bytes == 128 * MIB
        assert json.loads(row.source_identity_json)["snapshot_id"] == sid
        digest = row.sha256
    elapsed = monotonic() - start
    pilot.engine.dispose()
    (tmp_path / "catalog.db").unlink()
    original.unlink()
    before = monotonic()
    dest = tmp_path / "output"
    restore(reopened, sid, digest, key, dest)
    bits = [
        (dest / "data" / p).read_bytes() for p in ("private.bin", "public.bin", "inventory.json")
    ]
    assert hashlib.sha256(files.extract_one(*bits, "private/attachment")).digest() == expected
    print(
        f"128MiB snapshot {sid}, failed ack + reconciliation {elapsed:.2f}s, offline bytes {monotonic()-before:.2f}s"
    )
