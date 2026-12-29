"""DMZ service fixtures only. No remote API keys, mounted repository or Docker access."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import time
import wave
import zipfile
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from app.primary.manifest import MAX_BYTES
from app.primary.restic import _run_subprocess

DB = "instance/transcriptions.db"
AUDIO = "uploads/meeting.wav"
CHUNK = "uploads/_sessions/pending/chunk-0"
SESSION = "uploads/_sessions/pending/session.json"
MEMBERS = (DB, AUDIO, CHUNK, SESSION)


def _recording(sample: int = 2) -> bytes:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", ""))
        wav.writeframes(sample.to_bytes(2, "little") * 8000)
    return stream.getvalue()


def seed(root: Path, service: str) -> None:
    if service == "calcom":
        sql(
            root,
            """
            CREATE TABLE "EventType" (id integer PRIMARY KEY, slug text NOT NULL);
            CREATE TABLE "Booking" (
                uid text PRIMARY KEY, "eventTypeId" integer NOT NULL REFERENCES "EventType"(id)
            );
            INSERT INTO "EventType" VALUES (1, 'planning');
            INSERT INTO "Booking" VALUES ('meeting-001', 1);
            CREATE ROLE exporter LOGIN;
            GRANT SELECT ON "Booking", "EventType" TO exporter;
        """,
        )
        return
    if service != "speakr":
        raise ValueError("Unknown DMZ fixture")
    (root / DB).parent.mkdir(parents=True)
    (root / CHUNK).parent.mkdir(parents=True)
    (root / AUDIO).write_bytes(_recording())
    (root / CHUNK).write_bytes(b"pending audio")
    (root / SESSION).write_text(json.dumps({"id": "pending", "chunks": ["chunk-0"]}))
    (root / "pod-state").mkdir()
    (root / "pod-state/lease").write_text("synthetic-gpu-lease")
    with closing(sqlite3.connect(root / DB)) as db, db:
        db.execute("CREATE TABLE recording (transcript TEXT, path TEXT, sha256 TEXT)")
        db.execute("CREATE TABLE session (id TEXT, sha256 TEXT)")
        db.execute(
            "INSERT INTO recording VALUES ('Meeting transcript', ?, ?)",
            (AUDIO, hashlib.sha256((root / AUDIO).read_bytes()).hexdigest()),
        )
        db.execute(
            "INSERT INTO session VALUES ('pending', ?)",
            (hashlib.sha256((root / CHUNK).read_bytes()).hexdigest(),),
        )


def update_recording(root: Path, revision: int) -> None:
    """Two writes that would make a torn recording outside the writer lock."""
    audio = _recording(3 + revision % 32000)
    (root / AUDIO).write_bytes(audio)
    time.sleep(0.01)
    with closing(sqlite3.connect(root / DB)) as db, db:
        db.execute("UPDATE recording SET sha256=?", (hashlib.sha256(audio).hexdigest(),))


def restrict_socket(root: Path) -> None:
    """Once seeded, only the read-only role can connect to this source cluster."""
    (root / "data/pg_hba.conf").write_text("local postgres exporter trust\nlocal all all reject\n")
    sql(root, "SELECT pg_reload_conf()")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            sql(root, "SELECT current_user")
        except RuntimeError:
            return
        time.sleep(0.05)
    raise RuntimeError("Administrative access still enabled")


def _check_speakr(files: dict[str, bytes]) -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(files[DB])
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Broken Speakr database")
        if db.execute("SELECT * FROM recording").fetchall() != [
            ("Meeting transcript", AUDIO, hashlib.sha256(files[AUDIO]).hexdigest())
        ] or files[AUDIO] != _recording(int.from_bytes(files[AUDIO][-2:], "little")):
            raise ValueError("Recording does not match transcript")
        if db.execute("SELECT * FROM session").fetchall() != [
            ("pending", hashlib.sha256(files[CHUNK]).hexdigest())
        ] or json.loads(files[SESSION]) != {"id": "pending", "chunks": ["chunk-0"]}:
            raise ValueError("Incomplete pending session")


def export(root: Path, service: str) -> bytes:
    """Speakr is called inside the host writer barrier. PostgreSQL stays online."""
    if service == "calcom":
        rc, payload, _ = _run_subprocess(
            _command(
                root, "pg_dump", "-Fc", "--no-owner", "--no-acl", "-U", "exporter", "postgres"
            ),
            max_stdout_bytes=MAX_BYTES,
            timeout_seconds=30,
        )
        if rc or not payload.startswith(b"PGDMP"):
            raise ValueError("PostgreSQL export failed")
        return payload
    if service != "speakr":
        raise ValueError("Unknown DMZ fixture")
    # The fixture contains a fixed file set and uses SQLite rollback journals.
    for tree in (root / "instance", root / "uploads"):
        if tree.is_symlink():
            raise ValueError("Linked Speakr root")
        for path in tree.rglob("*"):
            if path.is_symlink() or (
                not path.is_dir() and str(path.relative_to(root)) not in MEMBERS
            ):
                raise ValueError("Unaccounted Speakr state")
    files = {}
    remaining = MAX_BYTES - 1024
    for name in MEMBERS:
        member = root / name
        info = member.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or member.resolve() != member.absolute()
            or not 0 < info.st_size <= remaining
        ):
            raise ValueError("Invalid Speakr file")
        with member.open("rb") as source:
            data = source.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError("Speakr file changed")
        files[name] = data
        remaining -= len(data)
    _check_speakr(files)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return output.getvalue()


def verify(payload: bytes, service: str, destination: Path) -> None:
    if not 0 < len(payload) <= MAX_BYTES or service not in {"calcom", "speakr"}:
        raise ValueError("Invalid DMZ fixture")
    destination.mkdir(mode=0o700)
    if service == "calcom":
        with postgres(destination):
            sql(
                destination,
                "CREATE ROLE importer LOGIN; GRANT CREATE ON SCHEMA public TO importer;",
            )
            _run(
                destination,
                "pg_restore",
                "--exit-on-error",
                "--single-transaction",
                "--no-owner",
                "--no-acl",
                "-U",
                "importer",
                "-d",
                "postgres",
                data=payload,
            )
            booking = sql(
                destination,
                """
                SELECT b.uid, e.slug FROM "Booking" b JOIN "EventType" e ON b."eventTypeId"=e.id
            """,
            )
            if booking != b"meeting-001|planning":
                raise ValueError("Booking and event mismatch")
        return
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        if (
            tuple(archive.namelist()) != MEMBERS
            or any(member.compress_type != zipfile.ZIP_STORED for member in archive.infolist())
            or sum(m.file_size for m in archive.infolist()) > MAX_BYTES
        ):
            raise ValueError("Unexpected Speakr inventory")
        for name in MEMBERS:
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as restored:
                restored.write(archive.read(name))
    _check_speakr({name: (destination / name).read_bytes() for name in MEMBERS})


def _command(root: Path, tool: str, *args: str) -> list[str]:
    # The tested alpine image is mounted read-only. Clients see only its binaries
    # and the dedicated socket. Each invocation gets a separate network namespace.
    command = [
        "/usr/bin/bwrap",
        "--die-with-parent",
        "--unshare-all",
        "--uid",
        "70",
        "--gid",
        "70",
        "--ro-bind",
        str((root / "image").resolve(strict=True)),
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/local/bin:/usr/bin:/bin",
        "--setenv",
        "PGHOST",
        "/run/postgresql",
    ]
    if tool in ("initdb", "postgres"):
        command.extend(["--bind", str(root / "data"), "/var/lib/postgresql", "--bind"])
    else:
        command.append("--ro-bind")
    return [*command, str(root / "socket"), "/run/postgresql", tool, *args]


def _run(root: Path, tool: str, *args: str, data: bytes = b"") -> bytes:
    result = subprocess.run(
        _command(root, tool, *args), input=data, capture_output=True, timeout=30
    )
    if result.returncode:
        raise RuntimeError(f"Disposable PostgreSQL {tool} failed")
    return result.stdout.strip()


def sql(root: Path, query: str) -> bytes:
    return _run(
        root, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", "postgres", data=query.encode()
    )


@contextmanager
def postgres(root: Path) -> Iterator[None]:
    """Fresh disposable PG18 cluster from the offline image prepared by the test harness."""
    root.mkdir(exist_ok=True)
    with ExitStack() as cleanup:
        image = root / "image"
        image.symlink_to(Path(os.environ["HB_PG18_ROOT"]).resolve(strict=True))
        cleanup.callback(image.unlink)
        for directory in (root / "data", root / "socket"):
            directory.mkdir(mode=0o700)
            cleanup.callback(shutil.rmtree, directory)
        if _run(root, "pg_dump", "--version") != b"pg_dump (PostgreSQL) 18.7":
            raise ValueError("Expected pg_dump 18.7")
        _run(
            root,
            "initdb",
            "-D",
            "/var/lib/postgresql",
            "--no-locale",
            "-E",
            "UTF8",
            "--auth-local=trust",
            "--auth-host=reject",
        )
        command = _command(
            root, "postgres", "-D", "/var/lib/postgresql", "-h", "", "-k", "/run/postgresql"
        )
        with subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ) as server:
            try:
                deadline = time.monotonic() + 15
                while server.poll() is None and time.monotonic() < deadline:
                    try:
                        version = sql(root, "SHOW server_version_num")
                    except RuntimeError:
                        time.sleep(0.1)
                        continue
                    if version != b"180007":
                        raise ValueError("Expected PostgreSQL 18.7")
                    yield
                    return
                raise RuntimeError("Disposable PostgreSQL startup failed")
            finally:
                # The cluster is disposable. End its private PID namespace before removing it.
                server.terminate()
