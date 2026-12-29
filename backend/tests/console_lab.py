"""Loopback-only browser fixture. No application lifespan, real sources or file repository."""

import os
import time
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory

import uvicorn
from sqlalchemy.orm import Session
from test_primary import Memory, Source, setup

from app.core.db import get_session
from app.main import app
from app.models import Job, Target
from app.services import storage


def serve(root: Path) -> None:
    for key in list(os.environ):
        if key.startswith("HB_"):
            del os.environ[key]
    storage.STATE_DIR = root
    storage.REPOSITORY_ROOT = root / "absent"
    token = root / "proxy"
    channel = token_hex()
    token.write_text(channel)
    os.environ["HB_PROXY_TOKEN_FILE"] = str(token)
    os.environ["HB_PUBLIC_ORIGIN"] = "http://127.0.0.1:15173"

    pilot = setup(root, Memory(), Source(root), b"synthetic")
    with Session(pilot.engine) as db:
        db.get(Job, pilot.job_id).schedule_cron = "0 0 1 1 *"
        db.get(Target, pilot.target_id).name = "Invoice Ninja"
        db.add(Target(name="Audio library", plugin_name="audiobookshelf"))
        db.add(Target(name="Work repositories", plugin_name="gitea"))
        db.commit()
    assert pilot.tick()["results"][0]["status"] == "success"

    def sessions():
        with Session(pilot.engine) as session:
            yield session

    app.dependency_overrides[get_session] = sessions

    async def lab_proxy(scope, receive, send):
        # The real client must supply its own X-HB-CSRF header from the cookie.
        scope["headers"].extend(
            [
                (b"x-hb-proxy-token", channel.encode()),
                (b"x-hb-user", b"test-user"),
                (b"x-hb-role", b"operator"),
                (b"x-hb-expires", str(int(time.time()) + 300).encode()),
                (b"x-hb-session-csrf", b"test-session"),
            ]
        )
        await app(scope, receive, send)

    timer = pilot.scheduler(root)
    timer.start()
    try:
        uvicorn.run(lab_proxy, host="127.0.0.1", port=18765, lifespan="off", access_log=False)
    finally:
        timer.shutdown()
        pilot.engine.dispose()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        serve(Path(directory))
