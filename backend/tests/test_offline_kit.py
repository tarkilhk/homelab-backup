"""Exercise offline packaging with synthetic local images and no Docker daemon."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from scripts import offline_kit

READER = "sha256:" + "a" * 64
DATABASE = "sha256:" + "b" * 64


@pytest.fixture
def docker(monkeypatch):
    calls = []
    refs = {"reader:local": READER, "db:local": DATABASE}
    loaded = set()
    monkeypatch.setenv("DOCKER_HOST", "unix:///private/lab.sock")

    def run(command, **kwargs):
        assert command[:3] == ["docker", "--host", "unix:///private/lab.sock"]
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["timeout"] > 0
        operation = command[4]
        calls.append(operation)
        output = b""
        if operation == "inspect":
            ref = command[-1]
            if ref.startswith("sha256:"):
                assert ref in loaded
            output = (refs.get(ref, ref) + "\n").encode()
        elif operation == "save":
            image = command[-1]
            assert image in {READER, DATABASE}
            kwargs["stdout"].write(image.encode())
        elif operation == "load":
            loaded.add(kwargs["stdin"].read().decode())
        else:
            pytest.fail(f"Unexpected Docker operation {operation}")
        return subprocess.CompletedProcess(command, 0, output)

    monkeypatch.setattr(subprocess, "run", run)
    return calls, refs, loaded


def test_round_trip_exports_ids_and_rechecks_imports(tmp_path, docker, capsys):
    calls, _, loaded = docker
    root = tmp_path / "kit"
    offline_kit.main(["create", str(root), "reader=reader:local", "database=db:local"])
    trusted = capsys.readouterr().out.strip()
    index = (root / "index.json").read_bytes()
    assert trusted == hashlib.sha256(index).hexdigest()
    assert b"reader:local" not in index
    assert (root / "offline_kit.py").read_bytes() == Path(offline_kit.__file__).read_bytes()
    assert (root / "OFFLINE-KIT.md").is_file()

    expected = {"reader": READER, "database": DATABASE}
    calls.clear()
    offline_kit.main(["verify", str(root), trusted])
    assert json.loads(capsys.readouterr().out) == expected
    assert calls == []
    offline_kit.main(["import", str(root), trusted])
    assert json.loads(capsys.readouterr().out) == expected
    assert loaded == {READER, DATABASE}
    assert calls == ["load", "inspect", "load", "inspect"]


@pytest.mark.parametrize("name", ["index.json", "offline_kit.py", "OFFLINE-KIT.md", "reader.tar"])
def test_tampering_prevents_any_import_even_when_other_images_are_valid(tmp_path, docker, name):
    calls, _, _ = docker
    root = tmp_path / "kit"
    trusted = offline_kit.create(root, ["reader=reader:local", "database=db:local"])
    calls.clear()
    with (root / name).open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError):
        offline_kit.verify(root, trusted, load=True)
    assert calls == []


def test_uses_the_separately_held_digest_and_refuses_links(tmp_path, docker):
    calls, _, _ = docker
    root = tmp_path / "kit"
    trusted = offline_kit.create(root, ["reader=reader:local"])
    calls.clear()
    with pytest.raises(ValueError, match="Untrusted"):
        offline_kit.verify(root, "0" * 64, load=True)
    archive = root / "reader.tar"
    archive.rename(tmp_path / "substitute")
    archive.symlink_to(tmp_path / "substitute")
    with pytest.raises((OSError, ValueError)):
        offline_kit.verify(root, trusted, load=True)
    assert calls == []


def test_wrong_local_image_after_load_stops_import(tmp_path, docker):
    calls, refs, _ = docker
    root = tmp_path / "kit"
    trusted = offline_kit.create(root, ["reader=reader:local", "database=db:local"])
    refs[DATABASE] = READER
    calls.clear()
    with pytest.raises(ValueError, match="ID mismatch"):
        offline_kit.verify(root, trusted, load=True)
    assert calls == ["load", "inspect"]


@pytest.mark.parametrize(
    "specs",
    [
        ["../reader=reader:local"],
        ["reader=reader:local", "reader=db:local"],
        ["database=db:local"],
        ["reader=--help"],
    ],
)
def test_rejects_ambiguous_or_unsafe_roles(tmp_path, docker, specs):
    with pytest.raises(ValueError):
        offline_kit.create(tmp_path / "kit", specs)
    assert docker[0] == []


def test_remote_daemon_is_refused_and_existing_kits_never_overwritten(
    tmp_path, docker, monkeypatch
):
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.invalid:2376")
    with pytest.raises(ValueError, match="local Docker socket"):
        offline_kit.create(tmp_path / "remote", ["reader=reader:local"])
    with pytest.raises(FileExistsError):
        offline_kit.create(tmp_path, ["reader=reader:local"])
    assert docker[0] == []


def test_refuses_a_truncated_index_prefix_followed_by_extra_bytes(tmp_path, docker):
    root = tmp_path / "kit"
    offline_kit.create(root, ["reader=reader:local"])
    index = root / "index.json"
    approved = index.read_bytes().ljust(1024 * 1024)
    index.write_bytes(approved + b"unverified trailing content")
    with pytest.raises(ValueError):
        offline_kit.verify(root, hashlib.sha256(approved).hexdigest())


@pytest.mark.parametrize("host", ["", "unix:///var/run/docker.sock", "unix:///run/docker.sock"])
def test_no_default_daemon_for_import(tmp_path, docker, monkeypatch, host):
    root = tmp_path / "kit"
    trusted = offline_kit.create(root, ["reader=reader:local"])
    docker[0].clear()
    if host:
        monkeypatch.setenv("DOCKER_HOST", host)
    else:
        monkeypatch.delenv("DOCKER_HOST")
    with pytest.raises(ValueError):
        offline_kit.verify(root, trusted, load=True)
    assert not docker[0]
