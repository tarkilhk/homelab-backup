"""Monica 4.1.2 and MariaDB 12.3.4 with only the disposable web writer enabled."""

import base64
import json
import secrets

from tests.integration.work_lab import Lab

PINS = (
    "sha256:65095821c17843a0af17ddc9d6594084b15d824ca5bc1409037c9ccccb8e8318",
    "sha256:b34e1f2b9d369e43e98f3345357ad009bbbe05ccba97c83f1ee616b6f614d021",
)
MONICA, MARIADB = PINS
_MYSQL = 'export MYSQL_PWD="$MARIADB_PASSWORD"; '
_DB_READY = (
    "sh",
    "-ec",
    _MYSQL
    + """mariadb -h127.0.0.1 -umonica monica -Nse 'SELECT VERSION()' |
        grep -Fq '12.3.4-MariaDB-'""",
)
_READY = ("php", "-r", 'exit(@fsockopen("127.0.0.1",80) ? 0 : 1);')

_BOOT = r"""<?php
use App\Models\Account\Account;
use App\Services\Account\Activity\Activity\CreateActivity;
use App\Services\Contact\Contact\CreateContact;
use App\Services\Contact\Document\UploadDocument;
use Illuminate\Http\UploadedFile;

try {
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
    $email = 'owner@example.invalid';
    $password = hash_hmac('sha256', 'lab-user', config('app.key'));
"""

_SEED = r"""
    // Provide a synthetic country so account setup needs no IP geolocation.
    request()->headers->set('Cf-Ipcountry', 'SG');
    $account = Account::createDefault('Lab', 'Owner', $email, $password, '127.0.0.1');
    $contact = app(CreateContact::class)->execute([
        'account_id' => $account->id, 'author_id' => $account->users()->sole()->id,
        'first_name' => 'Mira', 'last_name' => 'Ledger',
        'is_birthdate_known' => false, 'is_deceased' => false, 'is_deceased_date_known' => false,
    ]);
    app(CreateActivity::class)->execute([
        'account_id' => $account->id, 'contacts' => [$contact->id],
        'summary' => 'Reviewed design', 'happened_at' => '2026-01-28',
    ]);
    $path = tempnam(sys_get_temp_dir(), 'hb-');
    file_put_contents($path, "Revision 12 approved\n");
    app(UploadDocument::class)->execute([
        'account_id' => $account->id, 'contact_id' => $contact->id,
        'document' => new UploadedFile($path, 'approval.txt', 'text/plain', null, true),
    ]);
    unlink($path);
"""

_READ = r"""
    if (!auth()->once(compact('email', 'password'))) exit(1);
    $account = auth()->user()->account;
    $contact = $account->contacts()->sole();
    $activity = $contact->activities()->sole();
    $document = $contact->documents()->sole();
    if (!$activity->account->is($account) || !$document->account->is($account)) exit(1);
    echo json_encode([config('monica.app_version'), $contact->first_name, $contact->last_name,
        $activity->summary, $activity->happened_at->toDateString(), $document->original_filename,
        $document->dataUrl()], JSON_THROW_ON_ERROR);
} catch (Throwable) {
    exit(1);
}
"""


def _records(lab: Lab, app: str, *, seed: bool) -> None:
    script = _BOOT + (_SEED if seed else "") + _READ
    result = lab.exec(app, "php", data=script.encode(), user="www-data")
    if json.loads(result) != [
        "4.1.2",
        "Mira",
        "Ledger",
        "Reviewed design",
        "2026-01-28",
        "approval.txt",
        "data:text/plain;base64," + base64.b64encode(b"Revision 12 approved\n").decode(),
    ]:
        raise ValueError("Unexpected Monica contact, activity or document")


def _boot(lab: Lab, key: str, payload: bytes | None = None) -> tuple[str, str]:
    storage = lab.volume()
    password = secrets.token_hex(24)
    db = lab.run(
        MARIADB,
        "-v",
        storage + (":/kit/storage:ro" if payload is None else ":/kit/storage"),
        "-e",
        "MARIADB_PASSWORD=" + password,
        "-e",
        "MARIADB_USER=monica",
        "-e",
        "MARIADB_DATABASE=monica",
        "-e",
        "MARIADB_ROOT_PASSWORD=" + secrets.token_hex(24),
    )
    lab.wait(db, *_DB_READY)
    if payload is not None:
        lab.exec(
            db,
            "sh",
            "-ec",
            _MYSQL
            + """cd /kit
                tar xzf - monica.sql storage
                mariadb --binary-mode --local-infile=0 -umonica monica < monica.sql""",
            data=payload,
        )
    app = lab.run(
        MONICA,
        "-v",
        storage + ":/var/www/html/storage",
        "-e",
        "APP_KEY=" + key,
        "-e",
        "DB_HOST=127.0.0.1",
        "-e",
        "DB_USERNAME=monica",
        "-e",
        "DB_DATABASE=monica",
        "-e",
        "DB_PASSWORD=" + password,
        "-e",
        "QUEUE_CONNECTION=database",
        "-e",
        "CHECK_VERSION=false",
        "-e",
        "MAIL_MAILER=array",
        "-e",
        "APP_DEBUG=false",
        "--entrypoint",
        "sh",
        command=("-ec", "exec /usr/local/bin/entrypoint.sh apache2-foreground >/dev/null 2>&1"),
    )
    lab.wait(app, *_READY, timeout=300)
    return db, app


def capture(lab: Lab, scope: str, key: str) -> bytes:
    assert scope == "monica"
    db, app = _boot(lab, key)
    _records(lab, app, seed=True)
    lab.stop(app)
    try:
        lab.cut()
        return lab.exec(
            db,
            "sh",
            "-ec",
            _MYSQL
            + """cd /kit
                umask 077
                mariadb-dump --single-transaction --hex-blob -umonica monica > monica.sql
                tar czf - monica.sql storage""",
        )
    finally:
        lab.start(app)
        lab.wait(app, *_READY)


def verify(lab: Lab, scope: str, key: str, payload: bytes) -> None:
    assert scope == "monica"
    db, app = _boot(lab, key, payload)
    lab.stop(app)
    lab.restart(db)
    lab.wait(db, *_DB_READY)
    lab.start(app)
    lab.wait(app, *_READY)
    _records(lab, app, seed=False)
