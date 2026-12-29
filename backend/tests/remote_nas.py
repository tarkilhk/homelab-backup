"""Small, fixed NAS data sets for the isolated pull drill. No application dispatch."""

from __future__ import annotations

import hashlib
import io
import os
import re
import sqlite3
import stat
import subprocess
import zipfile
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.plugins.gitea.plugin import GiteaPlugin
from app.plugins.vaultwarden.plugin import VaultWardenPlugin
from app.primary.manifest import MAX_BYTES

_REPO = "repos/work/site.git"
_NOTE = b"fixture note attachment"
_SEND = b"fixture Send"
_PACKAGE = b"NAS-only release"
_REPORT = b"NAS-only commit\n"
_INI = b"[database]\nDB_TYPE = sqlite3\n"
_BARE_CONFIG = b"[core]\n  bare = true\n"
_VAULT = {
    "attachments/note/file": _NOTE,
    "sends/send/file": _SEND,
    "config.json": b'{"signup_allowed":false}',
}
_GITEA = {
    "app.ini": _INI,
    "data/conf/app.ini": _INI,
    "data/packages/release": _PACKAGE,
    f"{_REPO}/config": _BARE_CONFIG,
    f"{_REPO}/HEAD": b"ref: refs/heads/main\n",
}


def _git(root: Path, *args: str, data: bytes = b"") -> bytes:
    # Never run repository hooks or load the developer's Git configuration.
    return subprocess.run(
        ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=root,
        env={
            "PATH": os.defpath,
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        },
        input=data,
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout


def _files(service: str) -> dict[str, bytes]:
    if service not in ("vaultwarden", "gitea"):
        raise ValueError("Unexpected NAS service")
    return _VAULT if service == "vaultwarden" else _GITEA


def seed(root: Path, service: str) -> None:
    files = _files(service)
    source = root / service
    source.mkdir(parents=True, mode=0o700)
    for name, data in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if service == "vaultwarden":
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        (source / "rsa_key.pem").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        with closing(sqlite3.connect(source / "db.sqlite3")) as db:
            db.executescript(
                """
                CREATE TABLE __diesel_schema_migrations(version TEXT);
                INSERT INTO __diesel_schema_migrations VALUES ('20240101000000');
                CREATE TABLE users(uuid TEXT);
                CREATE TABLE devices(uuid TEXT);
                CREATE TABLE organizations(uuid TEXT);
                CREATE TABLE ciphers(uuid TEXT PRIMARY KEY, notes TEXT);
                INSERT INTO ciphers VALUES ('note', 'NAS-only vault note');
                CREATE TABLE attachments(id TEXT, cipher_uuid TEXT REFERENCES ciphers, file_size INTEGER);
                CREATE TABLE sends(uuid TEXT, atype INTEGER, data TEXT);
                """
            )
            db.execute("INSERT INTO attachments VALUES ('file','note',?)", (len(_NOTE),))
            db.execute(
                "INSERT INTO sends VALUES ('send',1,?)",
                ('{"id":"file","size":%d}' % len(_SEND),),
            )
            db.commit()
    else:
        repo = source / _REPO
        _git(repo, "init", "--bare", "--template=", "--initial-branch=main")
        (repo / "config").write_bytes(_BARE_CONFIG)
        blob = _git(repo, "hash-object", "-w", "--stdin", data=_REPORT).strip()
        tree = _git(repo, "mktree", data=b"100644 blob " + blob + b"\treport.txt\n")
        commit = _git(repo, "commit-tree", tree.decode().strip(), "-m", "Fixture")
        (repo / "refs/heads/main").write_bytes(commit)
        with closing(sqlite3.connect(source / "data/gitea.db")) as db:
            db.execute("CREATE TABLE release(commit_id TEXT, package_sha256 TEXT)")
            db.execute(
                "INSERT INTO release VALUES (?,?)",
                (commit.decode().strip(), hashlib.sha256(_PACKAGE).hexdigest()),
            )
            db.commit()


def _check_names(names: set[str], service: str) -> None:
    expected = set(_files(service))
    if service == "vaultwarden":
        expected.update(("rsa_key.pem", "db.sqlite3"))
    else:
        expected.update(("data/gitea.db", f"{_REPO}/refs/heads/main"))
        objects = {
            n
            for n in names
            if re.fullmatch(re.escape(_REPO) + "/objects/[0-9a-f]{2}/[0-9a-f]{38}", n)
        }
        if len(objects) != 3:
            raise ValueError("Expected a Git commit, tree and blob")
        expected.update(objects)
    if names != expected:
        raise ValueError("Incomplete or unexpected NAS layout")


def _check_state(source: Path, service: str) -> bytes:
    if any((source / name).read_bytes() != data for name, data in _files(service).items()):
        raise ValueError("Unexpected NAS contents")
    if service == "vaultwarden":
        VaultWardenPlugin(service)._validate_staging(
            source, application_version="fixture", image_digest="fixture", source_revision="fixture"
        )
        with closing(
            sqlite3.connect((source / "db.sqlite3").as_uri() + "?mode=ro", uri=True)
        ) as db:
            note = db.execute(
                "SELECT notes FROM ciphers JOIN attachments ON uuid=cipher_uuid WHERE id='file'"
            ).fetchall()
            if note != [("NAS-only vault note",)]:
                raise ValueError("Missing vault note")
        return b""
    with closing(sqlite3.connect((source / "data/gitea.db").as_uri() + "?mode=ro", uri=True)) as db:
        head = (source / _REPO / "refs/heads/main").read_text().strip()
        package = hashlib.sha256((source / "data/packages/release").read_bytes()).hexdigest()
        if db.execute("SELECT * FROM release").fetchall() != [(head, package)]:
            raise ValueError("Unmatched repository and package")
        return "\n".join(db.iterdump()).encode()


def export(root: Path, service: str) -> bytes:
    """The caller holds the writer barrier. The NAS writes no archive to disk."""
    _files(service)
    source = root / service
    if source.resolve() != source or not source.is_dir():
        raise ValueError("Unexpected NAS root")
    paths: dict[str, Path] = {}
    total = 0
    for path in source.rglob("*"):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        total += info.st_size
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or total > MAX_BYTES
            or len(paths) >= len(_GITEA) + 5  # largest fixture adds DB, ref and 3 Git objects
        ):
            raise ValueError("Unsafe or oversized NAS payload")
        paths[path.relative_to(source).as_posix()] = path
    _check_names(set(paths), service)
    sql = _check_state(source, service)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, path in sorted(paths.items()):
            archive.write(path, name)
        if sql:
            archive.writestr("gitea-db.sql", sql)
    if output.tell() > MAX_BYTES:
        raise ValueError("NAS payload exceeds the transport limit")
    return output.getvalue()


def verify(payload: bytes, service: str, destination: Path) -> None:
    """Read the selected bytes into a fresh, private, fixture-owned directory."""
    if len(payload) > MAX_BYTES or destination.parent.resolve() != destination.parent:
        raise ValueError("Oversized NAS payload or unsafe lab destination")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or any(
            m.compress_type != zipfile.ZIP_STORED for m in archive.infolist()
        ):
            raise ValueError("Unexpected archive encoding")
        members = set(names)
        if service == "gitea":
            members.discard("gitea-db.sql")
        _check_names(members, service)
        destination.mkdir(mode=0o700)
        if service == "gitea":
            # The plugin consumes a path. Only the disposable reader stages a copy.
            with NamedTemporaryFile(dir=destination) as dump:
                dump.write(payload)
                dump.flush()
                GiteaPlugin(service)._validate_dump(
                    Path(dump.name), required_layout={"repos", "data/packages"}
                )
        for name in members:
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.read(name))
        sql = _check_state(destination, service)
        if service == "gitea":
            if archive.read("gitea-db.sql") != sql:
                raise ValueError("SQL dump differs from restored database")
            _git(destination, "clone", "--no-local", "--no-checkout", "--template=", _REPO, "clone")
            if _git(destination / "clone", "show", "HEAD:report.txt") != _REPORT:
                raise ValueError("Restored repository has the wrong commit")
