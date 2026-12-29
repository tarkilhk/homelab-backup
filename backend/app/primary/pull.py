"""Isolated trusted-side pull. No web routes, remote repository or remote schedules."""

from __future__ import annotations

import fcntl
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import Job, Run, TargetRun
from app.services.jobs import resolve_tag_to_targets

from .artifacts import cleanup_abandoned, staging, validate_backup_artifact, write_backup_bytes
from .exporter import HEADER_LIMIT, MEMBER, Export, Source
from .manifest import MAX_BYTES, find_capture
from .restic import Store, _run_subprocess

restore_capability = "manual"


@dataclass(frozen=True)
class Endpoint:
    """The fixture supplies a dedicated key and pinned host on a loopback-only route."""

    port: int
    user: str
    identity: Path
    hosts: Path

    def receive(self, capture: UUID) -> bytes:
        if (
            not re.fullmatch(r"[a-z_][a-z0-9_-]*", self.user)
            or not 0 < self.port <= 65535
            or any(
                not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(p)) or not p.is_file()
                for p in (self.identity, self.hosts)
            )
        ):
            raise ValueError("Invalid fixed endpoint")
        code, data, _ = _run_subprocess(
            [
                "/usr/bin/ssh",
                "-F",
                "/dev/null",
                "-nT",
                "-p",
                str(self.port),
                "-oBatchMode=yes",
                "-oIdentitiesOnly=yes",
                "-oIdentityAgent=none",
                "-oClearAllForwardings=yes",
                "-oStrictHostKeyChecking=yes",
                "-oGlobalKnownHostsFile=/dev/null",
                "-oUpdateHostKeys=no",
                f"-oUserKnownHostsFile={self.hosts}",
                "-i",
                str(self.identity),
                f"{self.user}@127.0.0.1",
                str(capture),
            ],
            timeout_seconds=60,
            max_stdout_bytes=MAX_BYTES + HEADER_LIMIT + 1,
        )
        if code:
            raise RuntimeError("Source did not confirm completion")
        return data


def recover(store: Store, source: Source, sid: str, digest: str) -> bytes:
    """Read only the selected, independently identified export for offline recovery."""
    store.check_identity()
    manifest = Export.decode(store.read(sid, "manifest.json", HEADER_LIMIT), source)
    if manifest.digest != digest:
        raise ValueError("Selected backup does not match")
    sidecar = manifest.sidecar()
    if store.read(sid, sidecar.metadata_path, HEADER_LIMIT) != sidecar.model_dump_json().encode():
        raise ValueError("Unexpected export metadata")
    data = store.read(sid, MEMBER, manifest.size_bytes)
    manifest.verify(data)
    store.check_identity()
    return data


@dataclass(frozen=True)
class Pull:
    engine: Engine
    job_id: int
    target_id: int
    store: Store
    scratch: Path
    marker: UUID
    source: Source
    endpoint: Endpoint

    def tick(self) -> tuple[str, Export] | None:
        with (self.scratch / ".hb-scratch-id").open("rb") as lease, Session(self.engine) as db:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if lease.read(64) != str(self.marker).encode():
                raise ValueError("Unexpected scratch")
            job = db.get(Job, self.job_id)
            if not job or job.archived_at or not job.enabled:
                return None
            targets = resolve_tag_to_targets(db, job.tag_id)
            if [(t.id, t.plugin_name) for t in targets] != [(self.target_id, self.source.service)]:
                return None
            return self._attempt(db, lease.fileno())

    def _attempt(self, db: Session, lease: int) -> tuple[str, Export] | None:
        for run in db.query(Run).filter_by(job_id=self.job_id, status="running"):
            run.status = "failed"
            run.finished_at = datetime.now(timezone.utc)
            for interrupted in run.target_runs:
                interrupted.status = "failed"
                interrupted.finished_at = run.finished_at
        db.flush()
        prior = (
            db.query(TargetRun)
            .filter_by(target_id=self.target_id)
            .filter(TargetRun.generation_id.is_not(None))
            .order_by(TargetRun.id.desc())
            .first()
        )
        row = TargetRun(
            run=Run(job_id=self.job_id, status="running"),
            target_id=self.target_id,
            status="running",
        )
        db.add(row)
        db.commit()
        result = None
        try:
            self.store.check_identity()
            found = None
            if prior and prior.status != "success":
                found = self._reconcile(prior)
            if found:
                sid, manifest = found
            else:
                sid, manifest = self._publish(db, row, lease)
            recover(self.store, self.source, sid, manifest.digest)
            row.generation_id = str(manifest.capture_id)
            row.sha256 = manifest.digest
            row.artifact_bytes = manifest.size_bytes
            row.source_identity_json = json.dumps(
                {
                    "source": self.source.model_dump(mode="json"),
                    "repository": self.store.repository_id,
                    "cut": manifest.cut_time.isoformat(),
                    "snapshot_id": sid,
                }
            )
            row.run.status = row.status = "success"
            result = sid, manifest
        except Exception:
            db.rollback()
            row.run.status = row.status = "failed"
            row.message = "Remote backup unconfirmed"
        row.run.finished_at = row.finished_at = datetime.now(timezone.utc)
        db.commit()
        return result

    def _reconcile(self, prior: TargetRun) -> tuple[str, Export] | None:
        intent = json.loads(prior.source_identity_json or "{}")
        if (
            intent.get("repository") != self.store.repository_id
            or intent.get("source") != self.source.model_dump(mode="json")
            or not prior.generation_id
            or not prior.sha256
        ):
            raise ValueError("Publication binding changed")
        capture = UUID(prior.generation_id)
        if (self.scratch / str(capture)).exists():
            cleanup_abandoned(self.scratch, scratch_id=self.marker, capture_id=capture)
        match = find_capture(self.store, str(capture), prior.sha256)
        if not match:
            return None
        sid, raw = match
        return sid, Export.decode(raw, self.source)

    def _publish(self, db: Session, row: TargetRun, lease: int) -> tuple[str, Export]:
        capture = uuid4()
        started = datetime.now(timezone.utc)
        header, _, data = self.endpoint.receive(capture).partition(b"\n")
        ended = datetime.now(timezone.utc)
        manifest = Export.decode(header, self.source)
        if manifest.capture_id != capture or not started <= manifest.cut_time <= ended:
            raise ValueError("Wrong capture or source clock")
        manifest.verify(data)
        # Persist before staging, so a killed worker can reclaim its own scratch.
        row.generation_id = str(capture)
        row.sha256 = manifest.digest
        row.source_identity_json = json.dumps(
            {
                "source": self.source.model_dump(mode="json"),
                "repository": self.store.repository_id,
            }
        )
        db.commit()
        with staging(
            self.scratch,
            scratch_id=self.marker,
            capture_id=capture,
            source_id=self.source.source_id,
            quota_bytes=MAX_BYTES + 2 * HEADER_LIMIT,
            deadline=time.monotonic() + 120,
        ) as stage:
            result = write_backup_bytes(
                stage,
                MEMBER,
                data,
                cut_time=manifest.cut_time,
                consistency_method=manifest.consistency,
            )
            if result.sidecar != manifest.sidecar():
                raise ValueError("Mismatched sidecar")
            validate_backup_artifact(stage.root, result.sidecar)
            stage.write_manifest(header)
            stage.check()
            self.store.check_identity()
            sid = self.store.commit(stage.root, lease_fd=lease)
            stage.check()
            return sid, manifest
