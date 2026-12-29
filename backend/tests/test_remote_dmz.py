"""Service data for the restricted DMZ pull, independent of the transport."""

import io
import os
import zipfile
from pathlib import Path

import pytest

from tests import remote_dmz as dmz


def test_speakr_recovers_transcript_audio_and_unfinished_session(tmp_path: Path) -> None:
    dmz.seed(tmp_path, "speakr")
    payload = dmz.export(tmp_path, "speakr")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert all(name.startswith(("uploads/", "instance/")) for name in archive.namelist())
    assert b"synthetic-gpu-lease" not in payload
    dest = tmp_path / "recovered"
    dmz.verify(payload, "speakr", dest)
    assert (dest / "uploads/_sessions/pending/chunk-0").read_bytes() == b"pending audio"
    with pytest.raises(FileExistsError):
        dmz.verify(payload, "speakr", dest)


@pytest.mark.parametrize("entry", ["uploads/_sessions/pending/chunk-0", "uploads/meeting.wav"])
def test_speakr_rejects_mixed_or_missing_files(tmp_path: Path, entry: str) -> None:
    dmz.seed(tmp_path, "speakr")
    path = tmp_path / entry
    path.write_bytes(b"another recording")
    with pytest.raises(ValueError):
        dmz.export(tmp_path, "speakr")
    path.unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        dmz.export(tmp_path, "speakr")


def test_speakr_rejects_links_and_oversize_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dmz.seed(tmp_path, "speakr")
    path = tmp_path / "uploads/meeting.wav"
    outside = tmp_path / "other"
    path.rename(outside)
    path.symlink_to(outside)
    with pytest.raises(ValueError):
        dmz.export(tmp_path, "speakr")
    path.unlink()
    outside.rename(path)
    monkeypatch.setattr(dmz, "MAX_BYTES", 1024)
    with pytest.raises(ValueError):
        dmz.export(tmp_path, "speakr")


@pytest.mark.skipif(not os.getenv("HB_PG18_ROOT"), reason="requires isolated PostgreSQL 18.7")
def test_online_booking_dump_recovers_in_fresh_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with dmz.postgres(tmp_path):
        dmz.seed(tmp_path, "calcom")
        with monkeypatch.context() as local:
            local.delenv("HB_PG18_ROOT")
            payload = dmz.export(tmp_path, "calcom")
        assert payload.startswith(b"PGDMP")
        assert dmz.sql(tmp_path, 'SELECT count(*) FROM "Booking"') == b"1"
    assert not (tmp_path / "socket/.s.PGSQL.5432").exists()
    dmz.verify(payload, "calcom", tmp_path / "independent")


@pytest.mark.parametrize(
    "name", ["instance/transcriptions.db-wal", "uploads/_sessions/pending/chunk-1"]
)
def test_speakr_never_omits_unexpected_state(tmp_path: Path, name: str) -> None:
    dmz.seed(tmp_path, "speakr")
    (tmp_path / name).write_bytes(b"unaccounted data")
    with pytest.raises(ValueError):
        dmz.export(tmp_path, "speakr")
