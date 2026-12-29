"""Exercise the NAS payloads without SSH, host controls or application containers."""

import shutil
import zipfile
from pathlib import Path

import pytest

from tests import remote_nas as nas


@pytest.mark.parametrize("service", ["vaultwarden", "gitea"])
def test_nas_recovers_without_source_and_refuses_existing_destination(
    tmp_path: Path, service: str
) -> None:
    source = tmp_path / "source"
    nas.seed(source, service)
    before = set(source.rglob("*"))
    payload = nas.export(source, service)
    assert set(source.rglob("*")) == before
    shutil.rmtree(source)
    restored = tmp_path / "restored"
    nas.verify(payload, service, restored)
    with pytest.raises(FileExistsError):
        nas.verify(payload, service, restored)
    with pytest.raises((ValueError, zipfile.BadZipFile)):
        nas.verify(payload[:-20], service, tmp_path / "partial")
    other = "vaultwarden" if service == "gitea" else "gitea"
    with pytest.raises(ValueError):
        nas.verify(payload, other, tmp_path / "wrong")


@pytest.mark.parametrize(
    "service,member",
    [
        ("vaultwarden", "attachments/note/file"),
        ("vaultwarden", "sends/send/file"),
        ("gitea", "data/packages/release"),
        ("gitea", "repos/work/site.git/refs/heads/main"),
    ],
)
def test_nas_refuses_lost_or_mixed_source_files(tmp_path: Path, service: str, member: str) -> None:
    nas.seed(tmp_path, service)
    path = tmp_path / service / member
    path.write_bytes(b"x" * path.stat().st_size)
    with pytest.raises((ValueError, RuntimeError)):
        nas.export(tmp_path, service)
    path.unlink()
    with pytest.raises((ValueError, RuntimeError)):
        nas.export(tmp_path, service)


@pytest.mark.parametrize("service", ["vaultwarden", "gitea"])
def test_nas_does_not_follow_links_or_truncate_large_payloads(
    tmp_path: Path, service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    nas.seed(tmp_path, service)
    link = tmp_path / service / "drift"
    link.symlink_to(tmp_path)
    with pytest.raises(ValueError):
        nas.export(tmp_path, service)
    link.unlink()
    monkeypatch.setattr(nas, "MAX_BYTES", 1024)
    with pytest.raises(ValueError):
        nas.export(tmp_path, service)
