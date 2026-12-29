"""Application-level proof using synthetic records and no connection to a source host."""

import hashlib
import json
import os
import secrets
import shutil
import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.db import Base
from app.models import Target
from app.primary.exporter import Export, Source
from app.primary.reader import read_export
from app.primary.restic import Store
from tests.integration.work_lab import SCOPES, Lab, work_recipe
from tests.restore_lab import RestoreService
from tests.test_remote_pull import make_pull

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_WORK_DRILL") != "1", reason="Requires disposable offline work images"
)


@pytest.mark.parametrize("generation", (1, 2))
@pytest.mark.parametrize("scope", SCOPES)
def test_detached_work_recovery(tmp_path: Path, scope: str, generation: int) -> None:
    service = scope.split("-")[0]
    recipe = work_recipe(scope)
    key = secrets.token_hex(16)
    source = Source.model_validate(
        dict(
            service=service,
            source_id=uuid4(),
            version=hashlib.sha256("\n".join(recipe.PINS).encode()).hexdigest(),
        )
    )
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    password = tmp_path / "key"
    password.touch(mode=0o600)
    password.write_text(secrets.token_hex(32))
    repository = tmp_path / "repository"
    store = Store.initialize(repository, password, binary)
    started = time.monotonic()

    class FixtureExport:
        # Exercise application consistency here. M4 separately covers SSH.
        def receive(self, capture_id: UUID) -> bytes:
            try:
                with Lab(recipe.PINS) as origin:
                    data: bytes = recipe.capture(origin, scope, key)
                    header = Export.header(source, capture_id, origin.require_cut(), data)
            except Exception as exc:
                # The real worker only returns a redacted failure. Preserve a safe lab location.
                import traceback

                frame = traceback.extract_tb(exc.__traceback__)[-3:]
                where = ", ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frame)
                pytest.fail(f"{scope} failed at {where} ({type(exc).__name__})", pytrace=False)
            return header + b"\n" + data

    worker = make_pull(tmp_path, store, source, FixtureExport())
    try:
        result = worker.tick()
    finally:
        worker.engine.dispose()
    assert result is not None
    sid, manifest = result
    assert store.snapshots() == [sid]
    (tmp_path / "catalog.db").unlink()
    shutil.rmtree(tmp_path / "scratch")
    selected = manifest.digest
    recovered = time.monotonic()
    detached = Store(repository, password, store.repository_id, binary)
    with pytest.raises(ValueError):
        read_export(detached, source.model_copy(update={"source_id": uuid4()}), sid, selected)
    payload = read_export(detached, source, sid, selected)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db, Lab(recipe.PINS) as lab:
            target = Target(
                name=scope,
                plugin_name=service,
                plugin_config_json=json.dumps({"lab": lab.identity.hex, "scope": scope}),
            )
            db.add(target)
            db.commit()
            restore = RestoreService(db, lab_destination=target, artifact_root=tmp_path)
            with pytest.raises(PermissionError):
                restore.restore_work(target.id, Lab(recipe.PINS), scope, key, payload)
            restore.restore_work(target.id, lab, scope, key, payload)
    finally:
        engine.dispose()
    print(
        scope,
        generation,
        sid,
        manifest.cut_time.isoformat(),
        len(payload),
        round(recovered - started, 2),
        round(time.monotonic() - recovered, 2),
    )
