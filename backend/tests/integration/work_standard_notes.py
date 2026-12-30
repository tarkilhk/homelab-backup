"""Standard Notes MySQL and upload recovery, using a disposable Protocol 004 client."""

import hashlib
import json
import os
import secrets
from pathlib import Path

from tests.integration.work_lab import Lab

PINS = (
    "sha256:b67de1ce3dd17a39a159371c7b177c593776e988faa52d0b725caac86fd87dbf",
    "sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea",
)
SERVER, MYSQL = PINS
_MYSQL = 'export MYSQL_PWD="$MYSQL_PASSWORD"; '
_READY = (
    "sh",
    "-ec",
    _MYSQL + r"""mysql -h127.0.0.1 -unotes -Ns notes -e 'SELECT VERSION()' | grep -q '^8\.4\.13'""",
)
# Use the image's own schema migrations. No sync worker, queues or HTTP ingress.
_MIGRATE = """
const db = require('./dist/src/Bootstrap/MigrationsDataSource').MigrationsDataSource
db.initialize().then(() => db.destroy()).catch(() => process.exit(1))
"""
_DATA = """
const db = require('./packages/syncing-server/dist/src/Bootstrap/MigrationsDataSource').MigrationsDataSource
const fs = require('node:fs')
const user = 'b358b9d0-7081-4a54-b97d-8974f75039d3'
const root = 'packages/files/dist/uploads/' + user
async function run() {
  const source = JSON.parse(fs.readFileSync(0, 'utf8'))
  await db.initialize()
  if (source) {
    const p = source.params
    await db.query(
      'INSERT INTO users(uuid,email,version,pw_nonce,kp_created,kp_origination,encrypted_password,created_at,updated_at) VALUES(?,?,?,?,?,?,?,NOW(),NOW())',
      [user,p.identifier,p.version,p.pw_nonce,p.created,p.origination,'disabled']
    )
    for (const r of source.items) {
      await db.query(
        'INSERT INTO items(uuid,user_uuid,content_type,content,items_key_id,enc_item_key,created_at,updated_at,created_at_timestamp,updated_at_timestamp,content_size) VALUES(?,?,?,?,?,?,NOW(),NOW(),1,1,?)',
        [r.uuid,user,r.content_type,r.content,r.items_key_id ?? null,r.enc_item_key,r.content.length]
      )
    }
    fs.mkdirSync(root)
    fs.writeFileSync(root + '/' + source.path, Buffer.from(source.bytes,'base64'))
  } else {
    const [params] = await db.query(
      'SELECT email AS identifier,version,pw_nonce,kp_created AS created,kp_origination AS origination FROM users WHERE uuid=?',[user]
    )
    const items = await db.query(
      'SELECT uuid,content_type,content,LEFT(content,3) AS version,items_key_id,enc_item_key FROM items WHERE user_uuid=? AND deleted=0',[user]
    )
    const files = fs.readdirSync(root)
    if (items.length !== 3 || files.length !== 1) throw Error()
    const path = files[0]
    const {FSFileDownloader} = require('./packages/files/dist/src/Infra/FS/FSFileDownloader')
    const reader = new FSFileDownloader(root)
    const size = await reader.getFileSize(path)
    const stream = await reader.createDownloadStream(path,0,size-1)
    const chunks = []
    for await (const chunk of stream) chunks.push(chunk)
    const bytes = Buffer.concat(chunks).toString('base64')
    process.stdout.write(JSON.stringify({params,items,path,bytes}))
  }
  await db.destroy()
}
run().catch(() => process.exit(1))
"""


def _start(lab: Lab, payload: bytes | None = None) -> tuple[str, str]:
    uploads = lab.volume()
    password = secrets.token_hex(20)
    db = lab.run(
        MYSQL,
        "-e",
        "MYSQL_DATABASE=notes",
        "-e",
        "MYSQL_USER=notes",
        "-e",
        "MYSQL_PASSWORD=" + password,
        "-e",
        "MYSQL_ROOT_PASSWORD=" + secrets.token_hex(20),
        "-v",
        uploads + ":/kit/uploads",
    )
    lab.wait(db, *_READY, timeout=180)
    if payload is not None:
        lab.exec(
            db,
            "sh",
            "-ec",
            _MYSQL
            + """
            cd /kit
            tar xf - notes.sql uploads
            mysql --binary-mode --local-infile=0 -unotes notes < notes.sql
        """,
            data=payload,
        )
        lab.restart(db)
        lab.wait(db, *_READY)
    app = lab.run(
        SERVER,
        "-e",
        "DB_HOST=127.0.0.1",
        "-e",
        "DB_PORT=3306",
        "-e",
        "DB_TYPE=mysql",
        "-e",
        "DB_USERNAME=notes",
        "-e",
        "DB_PASSWORD=" + password,
        "-e",
        "DB_DATABASE=notes",
        "-v",
        uploads + ":/opt/server/packages/files/dist/uploads",
        "--entrypoint",
        "sh",
        command=("-ec", "trap 'exit 0' TERM; sleep infinity & wait"),
    )
    for part in ("auth", "syncing-server", "revisions"):
        lab.exec(
            app,
            "sh",
            "-ec",
            f"cd packages/{part}; node -r /opt/server/.pnp.cjs -",
            data=_MIGRATE.encode(),
        )
    return db, app


def _client(lab: Lab, app: str, key: str, backup: dict | None = None) -> bytes:
    bundle = Path(os.environ["HB_SN_CLIENT"]).read_bytes()
    if (
        hashlib.sha256(bundle).hexdigest()
        != "5acfff1757c3b3ffdcf4b1e3334c1d6a8323b5b212dd06a8d742db799ba5bc17"
    ):
        raise ValueError("Unexpected offline Protocol 004 client")
    lab.exec(app, "sh", "-ec", "cat > /tmp/client.cjs", data=bundle)
    return lab.exec(
        app,
        "node",
        "/tmp/client.cjs",
        data=json.dumps({"password": key, "backup": backup}).encode(),
    )


def _items(lab: Lab, app: str, data: bytes) -> bytes:
    return lab.exec(app, "node", "-r", "/opt/server/.pnp.cjs", "--eval", _DATA, data=data)


def capture(lab: Lab, scope: str, key: str) -> bytes:
    assert scope == "standard_notes"
    db, app = _start(lab)
    _items(lab, app, _client(lab, app, key))
    lab.stop(app)
    lab.cut()
    return lab.exec(
        db,
        "sh",
        "-ec",
        _MYSQL
        + """
        cd /kit
        umask 077
        mysqldump --single-transaction --set-gtid-purged=OFF --no-tablespaces --hex-blob -unotes notes > notes.sql
        tar cf - notes.sql uploads
    """,
    )


def verify(lab: Lab, scope: str, key: str, payload: bytes) -> None:
    assert scope == "standard_notes"
    _, app = _start(lab, payload)
    restored = json.loads(_items(lab, app, b"null"))
    assert _client(lab, app, key, restored) == b'"verified"'
