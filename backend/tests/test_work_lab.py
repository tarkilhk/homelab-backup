from datetime import timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.integration import work_lab

IMAGE = "sha256:" + "a" * 64


def test_work_lab_rejects_unbound_container_or_image(monkeypatch: pytest.MonkeyPatch) -> None:
    docker = Mock()
    monkeypatch.setattr(work_lab, "docker", docker)
    lab = work_lab.Lab((IMAGE,))
    with pytest.raises(ValueError):
        lab.run("latest")
    with pytest.raises(ValueError):
        lab.run(IMAGE, "-v", "/:/source")
    with pytest.raises(ValueError):
        lab.run(IMAGE, "--network=host")
    with pytest.raises(ValueError):
        lab.exec("unbound", "true")
    with pytest.raises(ValueError):
        lab.stop("unbound")
    docker.assert_not_called()


def test_work_lab_has_one_source_cut() -> None:
    lab = work_lab.Lab((IMAGE,))
    with pytest.raises(ValueError):
        lab.require_cut()
    lab.cut()
    assert lab.require_cut().tzinfo == timezone.utc
    with pytest.raises(ValueError):
        lab.cut()


def test_unrelated_or_used_destination_cannot_receive_work_data(tmp_path: Path) -> None:
    import json

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.core.db import Base
    from app.models import Target
    from tests.restore_lab import RestoreService

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        lab = work_lab.Lab((IMAGE,))
        target = Target(
            name="drill",
            plugin_name="gitea",
            plugin_config_json=json.dumps({"lab": lab.identity.hex, "scope": "gitea-nas"}),
        )
        db.add(target)
        db.commit()
        restore = RestoreService(db, lab_destination=target, artifact_root=tmp_path)
        for other in ("gitea-docker", "calcom"):
            with pytest.raises(PermissionError):
                restore.restore_work(target.id, lab, other, "fixture", b"data")
        lab.ids.append("in use")
        with pytest.raises(PermissionError):
            restore.restore_work(target.id, lab, "gitea-nas", "fixture", b"data")
    engine.dispose()
