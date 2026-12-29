"""Opt-in disconnected service fixtures behind a disposable loopback OpenSSH server."""

import os
import pwd
import secrets
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.models import Run
from app.primary.exporter import Source
from app.primary.pull import Endpoint, recover
from app.primary.restic import Store
from tests import remote_dmz, remote_nas
from tests.test_primary import Memory
from tests.test_remote_barrier import running_writer, wait_paused, wait_resumed
from tests.test_remote_pull import make_pull

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_REMOTE_DRILL") != "1", reason="Opt in to disposable loopback SSH fixtures"
)
BACKEND = Path(__file__).resolve().parents[2]


def _key(path):
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-q", "-N", "", "-t", "ed25519", "-f", str(path)],
        check=True,
        capture_output=True,
    )
    return " ".join(path.with_suffix(".pub").read_text().split()[:2])


@contextmanager
def ssh_server(root, source, fault="none"):
    """Separate client key, host key and forced command for every source."""
    host_key = _key(root / "host")
    client_key = _key(root / "client")
    authorized = tempfile.NamedTemporaryFile(dir=Path.home(), prefix=".hb-lab-", mode="w")
    authorized.write("restrict " + client_key + "\n")
    authorized.flush()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    known = root / "hosts"
    known.write_text(f"[127.0.0.1]:{port} {host_key}\n")
    user = pwd.getpwuid(os.getuid()).pw_name
    isolated = [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--chdir",
        "/lab",
        "--ro-bind",
        str(BACKEND / ".venv"),
        "/lab/.venv",
        "--ro-bind",
        str(BACKEND / "app"),
        "/lab/app",
        "--ro-bind",
        str(BACKEND / "tests"),
        "/lab/tests",
    ]
    if source.service == "calcom":
        for name in ["image", "socket"]:
            isolated.extend(
                ["--ro-bind", str((root / "source" / name).resolve()), "/source/" + name]
            )
    else:
        isolated.extend(
            [
                "--ro-bind",
                str(root / "source"),
                "/source",
                "--bind",
                str(root / "control"),
                "/control",
            ]
        )
    isolated.extend(
        [
            "/lab/.venv/bin/python",
            "-IB",
            "/lab/tests/integration/forced_export.py",
            source.service,
            source.version,
            str(source.source_id),
            fault,
        ]
    )
    config = root / "sshd_config"
    config.write_text(
        f"""
ListenAddress 127.0.0.1
Port {port}
HostKey {root}/host
PidFile {root}/pid
AuthorizedKeysFile {authorized.name}
AllowUsers {user}
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitUserRC no
PermitTTY no
DisableForwarding yes
UsePAM no
ForceCommand exec {shlex.join(isolated)}
"""
    )
    with subprocess.Popen(
        ["/usr/sbin/sshd", "-D", "-e", "-f", str(config)],
        stderr=subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin"},
    ) as server:
        try:
            deadline = time.monotonic() + 5
            while not (root / "pid").is_file():
                assert server.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
            yield Endpoint(port, user, root / "client", known)
        finally:
            server.terminate()
            authorized.close()
            server.wait(timeout=5)


@contextmanager
def lab(tmp_path, service, store, fault="none"):
    host = tmp_path / "host"
    host.mkdir(mode=0o700)
    root = host / "source"
    root.mkdir(mode=0o700)
    fixture = remote_nas if service in {"vaultwarden", "gitea"} else remote_dmz
    source = Source(service=service, version="fixture-1", source_id=uuid4())
    with (
        remote_dmz.postgres(root) if service == "calcom" else running_writer(host / "control")
    ) as writer:
        fixture.seed(root, service)
        with ssh_server(host, source, fault) as endpoint:
            worker = make_pull(tmp_path, store, source, endpoint)
            try:
                yield worker, writer, fixture
            finally:
                worker.engine.dispose()
    shutil.rmtree(host)


@pytest.mark.parametrize("service", ["speakr", "calcom"])
def test_pinned_loopback_pull(tmp_path, service):
    with lab(tmp_path, service, Memory()) as (worker, _, _):
        assert worker.tick()
        assert len(worker.store.snapshots()) == 1
        wrong = tmp_path / "wrong"
        wrong.write_text(f"[127.0.0.1]:{worker.endpoint.port} {_key(tmp_path/'different')}\n")
        assert replace(worker, endpoint=replace(worker.endpoint, hosts=wrong)).tick() is None
        assert len(worker.store.snapshots()) == 1


@pytest.mark.parametrize("service", ["vaultwarden", "gitea", "speakr", "calcom"])
def test_detached_service_recovery(tmp_path, service):
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    key = tmp_path / "repo.key"
    key.touch(mode=0o600)
    key.write_text(secrets.token_hex(32))
    store = Store.initialize(tmp_path / "repo", key, binary)
    with lab(tmp_path, service, store) as (worker, _, fixture):
        source = worker.source
        original = store.commit

        def lost_ack(root, *, lease_fd):
            original(root, lease_fd=lease_fd)
            raise TimeoutError

        store.commit = lost_ack
        assert worker.tick() is None
        store.commit = original
        # Reconcile with the network path unavailable.
        sid, manifest = replace(worker, endpoint=replace(worker.endpoint, port=0)).tick()
        with Session(worker.engine) as db:
            assert [r.status for r in db.query(Run).order_by(Run.id)] == ["failed", "success"]
        assert store.snapshots() == [sid]
        assert [f.name for f in worker.scratch.iterdir()] == [".hb-scratch-id"]
    (tmp_path / "catalog.db").unlink()
    shutil.rmtree(tmp_path / "scratch")
    reopened = Store(tmp_path / "repo", key, store.repository_id, binary)
    payload = recover(reopened, source, sid, manifest.digest)
    fixture.verify(payload, service, tmp_path / "restored")
    print(service, len(payload), manifest.consistency, sid)


@pytest.mark.parametrize("service", ["vaultwarden", "gitea", "speakr"])
@pytest.mark.parametrize("fault", ["truncate", "exit"])
def test_no_success_after_dropped_transfer(tmp_path, service, fault):
    with lab(tmp_path, service, Memory(), fault) as (worker, writer, _):
        control = tmp_path / "host/control"
        assert worker.tick() is None
        assert (control / "sent").read_text() == fault
        wait_resumed(control, (control / "writer").stat().st_mtime_ns)
        assert writer.poll() is None
        assert not worker.store.snapshots()
        with Session(worker.engine) as db:
            assert db.query(Run).one().status == "failed"


def _central(engine_url, job_id, target_id, scratch, marker, source, endpoint):
    from apscheduler.schedulers.blocking import BlockingScheduler
    from sqlalchemy import create_engine

    from app.primary.pull import Pull

    worker = Pull(
        create_engine(engine_url), job_id, target_id, Memory(), scratch, marker, source, endpoint
    )
    timer = BlockingScheduler(timezone="UTC")
    timer.add_job(worker.tick, "date")
    timer.add_job(worker.tick, "interval", seconds=2)
    timer.start()


def test_central_loss_while_writer_paused(tmp_path):
    import multiprocessing

    with lab(tmp_path, "speakr", Memory(), "stall") as (worker, _, _):
        control = tmp_path / "host/control"
        process = multiprocessing.get_context("spawn").Process(
            target=_central,
            args=(
                str(worker.engine.url),
                worker.job_id,
                worker.target_id,
                worker.scratch,
                worker.marker,
                worker.source,
                worker.endpoint,
            ),
        )
        process.start()
        try:
            stamp = wait_paused(control, timeout=12)
        finally:
            process.kill()
            process.join(5)
        assert not process.is_alive()
        wait_resumed(control, stamp, timeout=8)
        time.sleep(2.2)  # a missed central interval must not trigger a host-local capture
        with Session(worker.engine) as db:
            assert db.query(Run).one().status == "running"
        assert (control / "attempts").read_bytes() == b"x"
        assert worker.tick()
        with Session(worker.engine) as db:
            assert [r.status for r in db.query(Run).order_by(Run.id)] == ["failed", "success"]
        assert (control / "attempts").read_bytes() == b"xx"


def test_dead_writer_blocks_transfer_and_arms_host_alert(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    with lab(tmp_path, "vaultwarden", Memory(), "stall") as (worker, writer, _):
        control = tmp_path / "host/control"
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(worker.tick)
            wait_paused(control, timeout=10)
            writer.kill()
            writer.wait(timeout=3)
            assert result.result(timeout=12) is None
        name, deadline = (control / "resume-required.prom").read_text().split()
        assert name == "homelab_backup_resume_deadline_seconds"
        assert float(deadline) <= time.time() + 12
        assert not worker.store.snapshots()
        assert (control / "attempts").read_bytes() == b"x"


@pytest.mark.parametrize("service", ["gitea", "speakr"])
def test_disconnect_during_host_pause(tmp_path, service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    children = []
    popen = subprocess.Popen

    def remember_client(argv, **kwargs):
        child = popen(argv, **kwargs)
        if argv[0] == "/usr/bin/ssh":
            children.append(child)
        return child

    with lab(tmp_path, service, Memory(), "stall") as (worker, writer, _):
        control = tmp_path / "host/control"
        monkeypatch.setattr(subprocess, "Popen", remember_client)
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(worker.tick)
            stamp = wait_paused(control, timeout=10)
            (client,) = children
            client.kill()
            assert result.result(timeout=8) is None
        wait_resumed(control, stamp, timeout=8)
        assert writer.poll() is None
        assert not worker.store.snapshots()
        with Session(worker.engine) as db:
            assert db.query(Run).one().status == "failed"
