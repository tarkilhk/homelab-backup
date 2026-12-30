"""Cal.com 6.2.0 with an online PostgreSQL 18.7 cut in a disconnected lab."""

import hashlib
import json
import secrets

from tests.integration.work_lab import Lab

PINS = (
    "sha256:ace3bb1219fb7306585ab9f4d94d41af7ee064c343db0498173436bbe857bd49",
    "sha256:6ffe8a1f493d046f17c6ba72238347d9b9c63bf90d1dd385ecee394942eaf8bc",
)
CALCOM, POSTGRES = PINS
_TS = ("/calcom/node_modules/.bin/ts-node", "--transpile-only", "--eval")
_URL = "http://127.0.0.1:3000"
_READY = ("curl", "-fsSL", "-o", "/dev/null", _URL + "/auth/login")


def _sql(lab: Lab, db: str, query: str) -> bytes:
    return lab.exec(
        db,
        "psql",
        "-XAt",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "postgres",
        "calendso",
        data=query.encode(),
    )


def _database(lab: Lab) -> tuple[str, str]:
    db = lab.run(
        POSTGRES,
        "-e",
        "POSTGRES_DB=calendso",
        "-e",
        "POSTGRES_PASSWORD=" + secrets.token_hex(24),
    )
    lab.wait(db, "pg_isready", "-h", "127.0.0.1", "-U", "postgres")
    assert _sql(lab, db, "SHOW server_version_num;").strip() == b"180007"
    password = secrets.token_hex(24)
    _sql(
        lab,
        db,
        f"""
        CREATE ROLE calcom LOGIN PASSWORD '{password}';
        ALTER DATABASE calendso OWNER TO calcom;
    """,
    )
    return db, password


def _app(lab: Lab, password: str, key: str) -> str:
    url = f"postgresql://calcom:{password}@127.0.0.1:5432/calendso"
    app = lab.run(
        CALCOM,
        "-e",
        "DATABASE_URL=" + url,
        "-e",
        "DATABASE_DIRECT_URL=" + url,
        "-e",
        "DATABASE_HOST=127.0.0.1:5432",
        "-e",
        "NEXT_PUBLIC_WEBAPP_URL=" + _URL,
        "-e",
        "NEXTAUTH_URL=" + _URL,
        "-e",
        "NEXTAUTH_SECRET=" + hashlib.sha256(("auth-" + key).encode()).hexdigest(),
        "-e",
        "CALENDSO_ENCRYPTION_KEY=" + key,
        "-e",
        "NODE_ENV=production",
        "-e",
        "NEXT_TELEMETRY_DISABLED=1",
    )
    lab.wait(app, *_READY, timeout=240)
    return app


def _check_pages(lab: Lab, app: str) -> None:
    for path, title in (
        ("/phase-a/phase-a-event", b"Synthetic Event A"),
        ("/booking/phase-a-booking", b"Synthetic Booking A"),
    ):
        if title not in lab.exec(app, "curl", "-fsSL", _URL + path):
            raise ValueError("Cal.com page missing fixture content")


def capture(lab: Lab, scope: str, key: str) -> bytes:
    assert scope == "calcom"
    db, password = _database(lab)
    app = _app(lab, password, key)
    user = {
        "username": "phase-a",
        "full_name": "Synthetic Phase A",
        "email_address": "phase-a@example.invalid",
        "password": "Lab-A1-" + secrets.token_hex(16),
    }
    lab.exec(
        app,
        "curl",
        "-fsS",
        "--json",
        "@-",
        _URL + "/api/auth/setup",
        data=json.dumps(user).encode(),
    )
    marker = lab.exec(
        app,
        *_TS,
        """
        import { symmetricEncrypt } from "./packages/lib/crypto";
        process.stdout.write(symmetricEncrypt("fixture-calendar", process.env.CALENDSO_ENCRYPTION_KEY));
        """,
    ).decode()
    _sql(
        lab,
        db,
        rf"""
        SELECT id AS host FROM users WHERE username = 'phase-a' \gset
        INSERT INTO "Schedule" ("userId", name, "timeZone")
        VALUES (:host, 'Synthetic Schedule A', 'UTC') RETURNING id AS schedule \gset
        UPDATE users SET "completedOnboarding" = true, "defaultScheduleId" = :schedule
        WHERE id = :host;
        INSERT INTO "EventType" ("userId", title, slug, length, "scheduleId")
        VALUES (:host, 'Synthetic Event A', 'phase-a-event', 30, :schedule)
        RETURNING id AS event \gset
        INSERT INTO "_user_eventtype" ("A", "B") VALUES (:event, :host);
        INSERT INTO "Booking" (
          uid, "userId", "eventTypeId", title, "startTime", "endTime", "scheduledJobs"
        ) VALUES (
          'phase-a-booking', :host, :event, 'Synthetic Booking A',
          '2030-01-01T10:00:00Z', '2030-01-01T10:30:00Z', ARRAY[]::text[]
        ) RETURNING id AS booking \gset
        INSERT INTO "Attendee" ("bookingId", email, name, "timeZone")
        VALUES (:booking, 'attendee-a@example.invalid', 'Synthetic Attendee A', 'UTC');
        INSERT INTO "Credential" (type, key, "encryptedKey", "userId")
        VALUES ('synthetic_calendar', '{{}}', '{marker}', :host);

        CREATE ROLE exporter LOGIN;
        REVOKE CONNECT, TEMPORARY ON DATABASE postgres, template1 FROM PUBLIC;
        REVOKE TEMPORARY ON DATABASE calendso FROM PUBLIC;
        GRANT SELECT ON ALL TABLES IN SCHEMA public TO exporter;
        GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO exporter;
    """,
    )
    _check_pages(lab, app)
    lab.cut()
    return lab.exec(db, "pg_dump", "-Fc", "--no-owner", "--no-acl", "-U", "exporter", "calendso")


def verify(lab: Lab, scope: str, key: str, payload: bytes) -> None:
    assert scope == "calcom"
    db, password = _database(lab)
    lab.exec(
        db,
        "pg_restore",
        "--single-transaction",
        "--no-owner",
        "--no-acl",
        "-U",
        "calcom",
        "-d",
        "calendso",
        data=payload,
    )
    app = _app(lab, password, key)
    # The image's PID 1 shell does not forward TERM to its Next.js server.
    lab.exec(app, "pkill", "-TERM", "^next-server")
    lab.stop(app)
    lab.restart(db)
    lab.wait(db, "pg_isready", "-h", "127.0.0.1", "-U", "postgres")
    lab.start(app)
    lab.wait(app, *_READY, timeout=240)
    _check_pages(lab, app)
    # No real providers, jobs or webhooks. Decrypt the restored, inert calendar marker.
    marker = _sql(
        lab,
        db,
        """SELECT "encryptedKey" FROM "Credential" WHERE type = 'synthetic_calendar';""",
    )
    lab.exec(
        app,
        *_TS,
        """
        import { symmetricDecrypt } from "./packages/lib/crypto";
        const value = require("fs").readFileSync(0, "utf8").trim();
        if (symmetricDecrypt(value, process.env.CALENDSO_ENCRYPTION_KEY) !== "fixture-calendar")
          process.exit(1);
        """,
        data=marker,
    )
