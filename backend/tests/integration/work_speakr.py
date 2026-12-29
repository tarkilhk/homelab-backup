"""Speakr 0.12.17-lite with local storage and no transcription provider."""

from tests.integration.work_lab import Lab

SPEAKR = "sha256:d67168522355a7991c4b7b632246a214acace0dc352a74164d6eb7bf0e0487a5"
PINS = (SPEAKR,)
_READY = (
    "python",
    "-c",
    "from urllib.request import urlopen; urlopen('http://127.0.0.1:8899/robots.txt', timeout=3)",
)
# Run the exact image's models and storage routines alongside its HTTP server.
_FIXTURE = """
import io, json, sys, wave
from hashlib import sha256
from pathlib import Path
from src.app import app, db
from src.models.recording import Recording
from src.models.recording_session import RecordingSession
from src.models.user import User

assert Path('VERSION').read_text().strip() == 'v0.12.17'
app.app_context().push()
uploads = Path(app.config['UPLOAD_FOLDER'])
assert uploads == Path('/data/uploads')
assert app.secret_key == Path('/data/instance/secret_key').read_text().strip()
signer = app.session_interface.get_signing_serializer(app)
key = sys.stdin.buffer.read()
transcript = 'The next review is on Friday.'
buffer = io.BytesIO()
with wave.open(buffer, 'wb') as output:
    output.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
    output.writeframes(bytes(range(256)) * 32)
audio = buffer.getvalue()
chunk = audio[:512]
"""
_SEED = """
from src.api.recording_sessions import _write_session_manifest
from src.models.api_token import APIToken
from src.services.storage.locator import build_local_locator

owner = User(username='fixture', email='fixture@example.invalid')
db.session.add(owner)
db.session.flush()
db.session.add(APIToken(user_id=owner.id, token_hash=sha256(key).hexdigest(), scopes='["read"]'))
(uploads / 'review.wav').write_bytes(audio)
db.session.add(Recording(
    user_id=owner.id, title='Review', audio_path=build_local_locator('review.wav'),
    transcription=transcript, status='COMPLETED', mime_type='audio/wav',
    file_size=len(audio), file_hash=sha256(audio).hexdigest(),
    notes=signer.dumps({'marker': 'before capture'}),
))
pending = RecordingSession(user_id=owner.id, mime_type='audio/wav',
                           chunk_count=1, bytes_received=len(chunk))
db.session.add(pending)
db.session.commit()
_write_session_manifest(pending)
(uploads / '_sessions' / pending.id / 'chunk-000001.bin').write_bytes(chunk)
"""
_READ = """
from urllib.request import Request, urlopen
from src.services.recording_stitch import session_chunk_paths

owner = User.query.filter_by(username='fixture').one()
record = Recording.query.filter_by(user_id=owner.id).one()
assert record.status == 'COMPLETED'
assert signer.loads(record.notes) == {'marker': 'before capture'}

def fetch(path):
    url = f'http://127.0.0.1:8899/api/v1/recordings/{record.id}/' + path
    request = Request(url, headers={'Authorization': 'Bearer ' + key.decode()})
    with urlopen(request, timeout=15) as response:
        return response.read()

assert json.loads(fetch('transcript'))['raw'] == transcript
download = fetch('audio')
assert download == audio and sha256(download).hexdigest() == record.file_hash
pending = RecordingSession.query.filter_by(user_id=owner.id).one()
assert pending.status == 'recording' and pending.chunk_count == 1
folder = uploads / '_sessions' / pending.id
assert json.loads((folder / 'session.json').read_text()) == pending.to_dict()
part, = session_chunk_paths(str(folder))
assert Path(part).read_bytes() == chunk and pending.bytes_received == len(chunk)
"""


def _volumes(lab: Lab) -> tuple[str, tuple[str, ...]]:
    mounts = ("-v", lab.volume() + ":/data/instance", "-v", lab.volume() + ":/data/uploads")
    helper = lab.run(SPEAKR, *mounts, "--entrypoint", "sleep", command=("infinity",))
    return helper, mounts


def _start(lab: Lab, mounts: tuple[str, ...]) -> str:
    app = lab.run(
        SPEAKR,
        *mounts,
        command=(
            "gunicorn",
            "--workers",
            "1",
            "--bind",
            "127.0.0.1:8899",
            "--timeout",
            "120",
            "--no-control-socket",
            "src.app:app",
        ),
    )
    lab.wait(app, *_READY)
    return app


def capture(lab: Lab, scope: str, key: str) -> bytes:
    assert scope == "speakr"
    helper, mounts = _volumes(lab)
    app = _start(lab, mounts)
    lab.exec(app, "python", "-c", _FIXTURE + _SEED, data=key.encode())
    lab.stop(app)
    lab.cut()
    return lab.exec(helper, "tar", "-C", "/data", "-cf", "-", "instance", "uploads")


def verify(lab: Lab, scope: str, key: str, payload: bytes) -> None:
    assert scope == "speakr"
    helper, mounts = _volumes(lab)
    lab.exec(helper, "tar", "-C", "/data", "-xf", "-", data=payload)
    app = _start(lab, mounts)
    lab.restart(app)
    lab.wait(app, *_READY)
    lab.exec(app, "python", "-c", _FIXTURE + _READ, data=key.encode())
