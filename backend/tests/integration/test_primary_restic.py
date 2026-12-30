"""Exercise the 128 MiB upper bound with real pinned restic and lost-reply reconciliation via LocalWorker."""

from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

import pytest

from app.control.schemas import ReportedProfile
from app.control.worker import LocalBillingProfile, LocalWorker
from app.primary.billing import files
from app.primary.reader import restore
from app.primary.restic import Store
from tests.billing_fixture import Source
from tests.test_billing_limits import MIB, _dump

BILLING_SERVICE_ID = UUID("00000000-0000-4000-8000-000000000012")
BILLING_SOURCE_ID = UUID(int=12)


@pytest.mark.skipif(not os.getenv("HB_RESTIC_BINARY"), reason="Requires pinned local restic")
def test_reconcile_full_size_encrypted_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    password = tmp_path / "repo.key"
    password.touch(mode=0o600)
    password.write_text(secrets.token_hex(32))
    repo = tmp_path / "repo"
    store = Store.initialize(repo, password, binary)

    source = Source(tmp_path / "src")
    original = source.private / "attachment"
    original.write_bytes(os.urandom(64 * MIB))
    expected = hashlib.sha256(original.read_bytes()).digest()
    sql_size = 128 * MIB - sum(map(len, files.pack(*source.files())))
    source.dump = lambda: _dump(sql_size)  # type: ignore[method-assign]

    app_key = b"synthetic-128m-key"
    profile = LocalBillingProfile(
        profile=ReportedProfile(
            profile_id="invoiceninja_billing",
            service_id=BILLING_SERVICE_ID,
            source_id=BILLING_SOURCE_ID,
            plugin_name="invoiceninja_composite",
            display_name="Invoice Ninja",
            tier="work",
            scope_summary="Full-size billing capture.",
        ),
        source=source,
        app_key=app_key,
    )
    marker = uuid4()
    state_dir = tmp_path / "state"
    scratch_dir = tmp_path / "scratch"
    worker = LocalWorker(
        worker_id="docker",
        state_dir=state_dir,
        scratch_dir=scratch_dir,
        scratch_marker=marker,
        store=store,
        profiles=[profile],
        server_url="https://control.test",
        token="test-token",
    )

    real_commit = store.commit

    def lost_reply(root: Path, *, lease_fd: int, tags: tuple[str, ...] = ()) -> str:
        real_commit(root, lease_fd=lease_fd, tags=tags)
        raise TimeoutError("simulated lost commit reply")

    monkeypatch.setattr(store, "commit", lost_reply)
    started = monotonic()
    res1 = worker.run_backup(str(BILLING_SERVICE_ID), trigger="scheduled")
    assert res1["status"] == "failed"
    assert res1["error_code"] == "publication_uncertain"

    monkeypatch.setattr(store, "commit", real_commit)
    restarted = LocalWorker(
        worker_id="docker",
        state_dir=state_dir,
        scratch_dir=scratch_dir,
        scratch_marker=marker,
        store=store,
        profiles=[profile],
        server_url="https://control.test",
        token="test-token",
    )
    res2 = restarted.run_backup(str(BILLING_SERVICE_ID), trigger="scheduled")
    elapsed = monotonic() - started
    assert res2["status"] == "verified"
    assert source.count == 1  # Reconciled without recutting!
    assert len(store.snapshots()) == 1
    assert elapsed < 300

    snap_id = str(res2["snapshot_id"])
    digest = str(res2["manifest_digest"])
    assert set(store.snapshot_tags(snap_id)) == {
        f"service={BILLING_SERVICE_ID}",
        "invoiceninja_billing",
    }

    extracted = tmp_path / "extracted"
    restore(Store(repo, password, store.repository_id, binary), snap_id, digest, app_key, extracted)
    assert (
        hashlib.sha256((extracted / "assets/private/attachment").read_bytes()).digest() == expected
    )
