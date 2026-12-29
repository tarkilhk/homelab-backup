"""Exercise the pilot's scrape contract and evaluate alerts outside the application."""

import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.api.metrics import metrics
from app.services import storage


def test_empty_catalog_cannot_report_fresh_pilot_evidence(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path)
    monkeypatch.delenv("HB_EXPECTED_TARGETS_FILE", raising=False)
    lines = metrics(db_session).splitlines()
    for name in (
        "homelab_backup_scheduler_heartbeat_timestamp_seconds",
        "homelab_backup_billing_verified_cut_timestamp_seconds",
    ):
        assert f"# TYPE {name} gauge" in lines
        assert [line for line in lines if line.startswith(name)] == [f"{name} 0.000000"]


def test_external_pilot_alerts() -> None:
    promtool = shutil.which("promtool")
    if not promtool:
        pytest.skip("Install promtool to exercise the isolated Prometheus alert fixtures")
    subprocess.run(
        [promtool, "test", "rules", "pilot.test.yml"],
        cwd=Path(__file__).resolve().parents[2] / "deploy" / "monitoring",
        check=True,
    )
