"""Paperless-ngx 3.6.3 native ZIP on PG18.7, with no consumer, workers or inbox."""

import hashlib
import io
import json
import secrets
from zipfile import ZipFile

from tests.integration.work_lab import Lab

PINS = (
    "sha256:51992fd0d2b070a52c55b389025ee13d80991f05828f3c07b360e15d6a58b517",
    "sha256:6ffe8a1f493d046f17c6ba72238347d9b9c63bf90d1dd385ecee394942eaf8bc",
)
PAPERLESS, POSTGRES = PINS
_MANAGE = ("python", "manage.py")
_ZIP = "../export/cut.zip"
_ORIGINAL = b"Northstar delivery receipt 281\n"
_DB_READY = ("pg_isready", "-h", "127.0.0.1", "-U", "postgres")
_READY = (
    "python",
    "-c",
    "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/accounts/login/', timeout=5)",
)
_SERVER = """
python manage.py migrate --noinput
python manage.py runserver 127.0.0.1:8000 --noreload &
server=$!
trap 'kill "$server"; wait "$server" || :; exit 0' TERM
wait "$server"
"""

_SEED = """
import os
from django.contrib.auth.models import Permission, User
from django.db import transaction
from documents.models import Document
from PIL import Image, ImageDraw
from hashlib import sha256
from io import BytesIO

owner = User.objects.create_user("receiver", password=os.environ["LAB_PASSWORD"])
owner.user_permissions.add(Permission.objects.get(
    content_type__app_label="documents", codename="view_document",
))
image = Image.new("RGB", (220, 52), "white")
ImageDraw.Draw(image).text((10, 10), text, fill="black")
pdf = BytesIO()
image.save(pdf, format="PDF")
with transaction.atomic():
    doc = Document.objects.create(
        title="Shipping receipt", owner=owner, content=text, mime_type="text/plain",
        original_filename="receipt.txt", filename="receipt.txt",
        checksum=sha256(text.encode()).hexdigest(),
        archive_filename="receipt.pdf", archive_checksum=sha256(pdf.getvalue()).hexdigest(),
    )
    for path in (doc.source_path, doc.archive_path, doc.thumbnail_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    doc.source_path.write_bytes(text.encode())
    doc.archive_path.write_bytes(pdf.getvalue())
    image.save(doc.thumbnail_path)
"""

_READ = """
import hashlib, os, requests
from documents.models import Document
from documents.sanity_checker import check_sanity

doc = Document.objects.get()
assert doc.owner.username == "receiver"
assert doc.has_archive_version and doc.thumbnail_path.stat().st_size > 0
assert not check_sanity().has_error
url = "http://127.0.0.1:8000/api/documents/"
auth = ("receiver", os.environ["LAB_PASSWORD"])
# Only the body contains this word. Query the index via the owner's API.
search = requests.get(url, params={"query": "northstar"}, auth=auth, timeout=10)
search.raise_for_status()
hit, = search.json()["results"]
assert hit["id"] == doc.pk and hit["title"] == "Shipping receipt"
original = requests.get(url + f"{doc.pk}/download/?original=true", auth=auth, timeout=10)
original.raise_for_status()
print(hashlib.sha256(original.content).hexdigest())
"""


def _boot(lab: Lab, key: str, *, source: bool) -> tuple[str, str]:
    password = secrets.token_hex(24)
    db = lab.run(POSTGRES, "-e", "POSTGRES_PASSWORD=" + secrets.token_hex(24))
    lab.wait(db, *_DB_READY)
    version = lab.exec(
        db,
        "psql",
        "-XAtq",
        "-U",
        "postgres",
        "-v",
        "ON_ERROR_STOP=1",
        data=(
            f"CREATE ROLE paperless LOGIN PASSWORD '{password}';\n"
            "CREATE DATABASE paperless OWNER paperless;\n"
            "SHOW server_version_num;"
        ).encode(),
    )
    assert version.strip() == b"180007"
    app = lab.run(
        PAPERLESS,
        "--user",
        "paperless",
        "-e",
        "PAPERLESS_DBHOST=127.0.0.1",
        "-e",
        "PAPERLESS_DBPASS=" + password,
        "-e",
        "PAPERLESS_SECRET_KEY=" + key,
        "-e",
        "LAB_PASSWORD=" + hashlib.sha256(("receiver:" + key).encode()).hexdigest(),
        "-e",
        "PAPERLESS_CACHE_BACKEND=django.core.cache.backends.locmem.LocMemCache",
        "--entrypoint",
        "sh",
        command=("-ec", "exec sleep infinity" if source else _SERVER),
    )
    if source:
        # The only writer is the synchronous seed command. No HTTP intake, worker or inbox.
        lab.exec(app, *_MANAGE, "migrate", "--noinput")
    else:
        lab.wait(app, *_READY, timeout=180)
    return db, app


def _check_document(lab: Lab, app: str) -> None:
    digest = lab.exec(app, *_MANAGE, "shell", "-v", "0", data=_READ.encode())
    if digest.strip() != hashlib.sha256(_ORIGINAL).hexdigest().encode():
        raise ValueError("Paperless returned a different original")


def _check_zip(payload: bytes) -> None:
    with ZipFile(io.BytesIO(payload)) as archive:
        files = archive.infolist()
        assert len(files) == 5 and all(0 < f.file_size < 1024 * 1024 for f in files)
        names = set(archive.namelist())
        assert len(names) == len(files)
        assert all("/" not in n and "\\" not in n and n not in {".", ".."} for n in names)
        assert archive.testzip() is None
        assert json.loads(archive.read("metadata.json"))["version"] == "3.6.3"
        manifest = json.loads(archive.read("manifest.json"))
        (doc,) = [r for r in manifest if r["model"] == "documents.document"]
        assert names == {
            "metadata.json",
            "manifest.json",
            doc["__exported_file_name__"],
            doc["__exported_archive_name__"],
            doc["__exported_thumbnail_name__"],
        }
        assert archive.read(doc["__exported_file_name__"]) == _ORIGINAL


def capture(lab: Lab, scope: str, key: str) -> bytes:
    assert scope == "paperless"
    _, app = _boot(lab, key, source=True)
    script = f"text = {_ORIGINAL.decode()!r}\n" + _SEED
    lab.exec(app, *_MANAGE, "shell", "-v", "0", data=script.encode())
    # Fail if a future image starts accepting submissions before export.
    lab.exec(
        app,
        "python",
        "-c",
        "import socket; assert socket.socket().connect_ex(('127.0.0.1', 8000)) != 0",
    )
    lab.cut()
    lab.exec(
        app,
        *_MANAGE,
        "document_exporter",
        "../export",
        "--zip",
        "--zip-name",
        "cut",
        "--no-progress-bar",
    )
    payload = lab.exec(app, "cat", _ZIP)
    _check_zip(payload)
    return payload


def verify(lab: Lab, scope: str, key: str, payload: bytes) -> None:
    assert scope == "paperless"
    _check_zip(payload)
    db, app = _boot(lab, key, source=False)
    lab.exec(app, "sh", "-ec", "umask 077; cat > ../export/cut.zip", data=payload)
    # The native importer rebuilds the search index from the restored documents.
    lab.exec(app, *_MANAGE, "document_importer", _ZIP, "--no-progress-bar")
    lab.stop(app)
    lab.restart(db)
    lab.wait(db, *_DB_READY)
    lab.start(app)
    lab.wait(app, *_READY)
    _check_document(lab, app)
