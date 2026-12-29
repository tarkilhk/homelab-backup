"""Local, disposable loopback-only billing stack. Never accepts a destination."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from app.primary.billing import IMAGES
from tests.integration import billing_mysql

PINS = tuple("sha256:" + pin for pin in IMAGES)
APP, DB, WEB = PINS
LIMIT = 64 * 1024 * 1024


def docker(*args, data=b"", strict=False, optional=False):
    host = os.environ["DOCKER_HOST"]
    if not host.startswith("unix:///") or Path(host[7:]).resolve() == Path("/run/docker.sock"):
        raise ValueError("Local socket required")
    env = {"PATH": os.environ["PATH"]}
    argv = list(args)
    if argv[0] in ("create", "run"):
        argv[1:1] = [
            "--cpus",
            "2",
            "--memory",
            "2g",
            "--log-opt",
            "max-size=4m",
            "--log-opt",
            "max-file=1",
        ]
    if argv[0] in ("create", "run") and "HB_DRILL_ID" in os.environ:
        argv[1:1] = ["--label", "hb.drill=" + os.environ["HB_DRILL_ID"]]
    for i, arg in enumerate(argv):
        if i and argv[i - 1] == "-e" and "=" in arg:
            name, value = arg.split("=", 1)
            argv[i] = name
            env[name] = value
    try:
        p = subprocess.run(
            ["docker", "--host", host, *argv], input=data, capture_output=True, env=env, timeout=120
        )
    except subprocess.SubprocessError:
        raise RuntimeError("Lab command interrupted") from None
    if len(p.stdout) > LIMIT or (strict and p.stderr) or (not optional and p.returncode):
        raise RuntimeError(f"Lab {args[0]} failed ({p.returncode})")
    return p.stdout


def isolated(state, db_id, image):
    mode = state["HostConfig"]["NetworkMode"]
    if (
        mode != ("none" if image == DB else "container:" + db_id)
        or state["Image"] != image
        or state["HostConfig"]["PortBindings"]
        or state["HostConfig"]["Privileged"]
    ):
        raise ValueError("Unsafe runtime")


class Lab:
    def __init__(self, root: Path, key: bytes, *, source=None):
        self.identity = uuid4()
        # Only the synthetic lab ID survives disposal if teardown cannot be confirmed.
        self.journal = root.parent / f"hb-intervention-{self.identity.hex}"
        self.root = root / self.identity.hex
        self.root.mkdir(mode=0o700)
        self.key = key.decode("ascii")
        self.pw = secrets.token_hex(20)
        self.ids = {}
        self.times = {}
        self.is_source = source is None
        self.origin = source

    def create(self, image, *args, command=()):
        name = "billing-" + self.identity.hex + "-" + image[7:12]
        cid = (
            docker(
                "create",
                "--name",
                name,
                "--pull",
                "never",
                "--no-healthcheck",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "384",
                "--network",
                "none" if image == DB else "container:" + self.ids[DB],
                *args,
                image,
                *command,
            )
            .decode()
            .strip()
        )
        if self.origin and cid in self.origin[1]:
            raise ValueError("Source container reused")
        self.ids[image] = cid
        self.state(image)
        return cid

    def state(self, image):
        state = json.loads(docker("inspect", self.ids[image]))[0]
        isolated(state, self.ids[DB], image)
        return state["State"]

    def mysql(self, argv, data):
        return docker("exec", "-i", self.ids[DB], *argv, data=data, strict=True)

    def php(self, script):
        return docker(
            "exec", "-i", "-w", "/var/www/app", self.ids[APP], "php", data=script.encode()
        )

    def ready(self, image):
        for _ in range(90):
            if not self.state(image)["Running"]:
                raise RuntimeError("Stopped lab service " + image[:12])
            if image == DB:
                response = docker(
                    "exec",
                    self.ids[DB],
                    "sh",
                    "-ec",
                    'MYSQL_PWD="$MYSQL_PASSWORD" mysql -h127.0.0.1 -uninja -Nse "SELECT 1" ninja',
                    optional=True,
                )
                if response.strip() == b"1":
                    return
            else:
                response = docker(
                    "exec",
                    self.ids[APP],
                    "php",
                    "-r",
                    'if (@fsockopen("127.0.0.1",9000)) echo "ready";',
                    optional=True,
                )
                if response == b"ready":
                    return
            time.sleep(1)
        raise RuntimeError("Lab readiness timed out")

    def boot(self, sql=None, files=None):
        if self.ids or (self.is_source != (sql is None and files is None)):
            raise ValueError("Fresh lab required")
        db = self.create(
            DB,
            "-v",
            "/var/lib/mysql",
            "-e",
            "MYSQL_DATABASE=ninja",
            "-e",
            "MYSQL_USER=ninja",
            "-e",
            "MYSQL_PASSWORD=" + self.pw,
            "-e",
            "MYSQL_ROOT_PASSWORD=" + secrets.token_hex(20),
        )
        docker("start", db)
        self.ready(DB)
        self.database_id = billing_mysql.writable_identity(self.mysql)
        if not self.is_source:
            if self.database_id == self.origin[0] or db in self.origin[1]:
                raise ValueError("Source identity reused")
            billing_mysql.restore(self.mysql, sql)
        config = [
            "APP_URL=http://" + self.identity.hex + ".invalid",
            "APP_KEY=" + self.key,
            "APP_ENV=production",
            "APP_DEBUG=false",
            "REQUIRE_HTTPS=false",
            "QUEUE_CONNECTION=database",
            "CACHE_DRIVER=file",
            "SESSION_DRIVER=file",
            "FILESYSTEM_DISK=local",
            "DB_TYPE=mysql",
            "DB_HOST=127.0.0.1",
            "DB_PORT=3306",
            "DB_DATABASE=ninja",
            "DB_USERNAME=ninja",
            "DB_PASSWORD=" + self.pw,
            "MAIL_MAILER=log",
            "IS_DOCKER=true",
        ]
        if self.is_source:
            config.extend(
                ["IN_USER_EMAIL=lab@example.invalid", "IN_PASSWORD=" + secrets.token_hex(20)]
            )
        app = self.create(
            APP,
            "-v",
            "/var/www/app/storage",
            "-v",
            "/var/www/app/public",
            *[x for item in config for x in ("-e", item)],
            "--entrypoint",
            "sh",
            command=(
                "-ec",
                (
                    "if [ ! -f /tmp/initialized ]; then touch /tmp/initialized; exec docker-entrypoint php-fpm -F; fi; "
                    if self.is_source
                    else ""
                )
                + "exec php-fpm -F",
            ),
        )
        if files:
            for subtree, path in [("private", "storage/app"), ("public", "public/logo")]:
                docker("cp", str(files / subtree) + "/.", app + ":/var/www/app/" + path)
            docker(
                "run",
                "--rm",
                "--pull",
                "never",
                "--network",
                "none",
                "--user",
                "0",
                "--volumes-from",
                app,
                "--entrypoint",
                "sh",
                APP,
                "-ec",
                "chown -R 1500:1500 storage/app public/logo; chmod -R a+rX public/logo",
            )
        docker("start", app)
        self.ready(APP)
        conf = self.root / "server.conf"
        conf.write_text(
            """server {
            listen 127.0.0.1:80;
            root /var/www/app/public;
            location /logo/ { try_files $uri =404; }
            location / { include fastcgi_params; fastcgi_param SCRIPT_FILENAME /var/www/app/public/index.php;
                fastcgi_pass 127.0.0.1:9000; }
        }"""
        )
        web = self.create(
            WEB,
            "--volumes-from",
            app + ":ro",
            "-v",
            str(conf) + ":/etc/nginx/conf.d/default.conf:ro",
        )
        docker("start", web)
        self.check()

    def check(self):
        for image in PINS:
            if not self.state(image)["Running"]:
                raise RuntimeError("Unhealthy lab")
        result = self.php(
            """<?php
        require 'vendor/autoload.php'; $app = require 'bootstrap/app.php';
        $app->make(Illuminate\\Contracts\\Console\\Kernel::class)->bootstrap();
        echo config('ninja.app_version').'/'.config('filesystems.default').'/'.App\\Models\\Company::count();
        """
        )
        if result.strip() != b"5.14.1/local/1":
            raise ValueError("Unsupported application, storage or account")
        for _ in range(15):
            raw = self.php(
                """<?php
                $ctx=stream_context_create(['http'=>['timeout'=>2,'follow_location'=>0]]);
                echo @file_get_contents('http://127.0.0.1/health', false, $ctx);
            """
            )
            if raw and json.loads(raw).get("status") == "ok":
                return True
            time.sleep(0.2)
        raise ValueError("Billing HTTP health check failed")

    def stop(self):
        for image in (WEB, APP):
            docker("stop", "-t", "15", self.ids[image])
            status = self.state(image)
            if status["Running"] or status["ExitCode"] != 0:
                raise RuntimeError("Unconfirmed drain")

    def resume(self):
        docker("start", self.ids[APP])
        self.ready(APP)
        docker("start", self.ids[WEB])
        self.check()

    @contextmanager
    def drain(self):
        self.check()
        journal = self.journal
        with journal.open("x") as f:
            f.write(self.identity.hex)
            f.flush()
            os.fsync(f.fileno())
        started = time.monotonic()
        try:
            self.stop()
            failure = None
            with billing_mysql.barrier(self.mysql):
                try:
                    yield
                except BaseException as exc:
                    # Let the fence verify its release before propagating the capture error.
                    failure = exc
            if billing_mysql.writable_identity(self.mysql) != self.database_id:
                raise RuntimeError("Writer identity changed")
            resumed = time.monotonic()
            self.resume()
            self.times["resume"] = time.monotonic() - resumed
            self.times["pause"] = time.monotonic() - started
            journal.unlink()
            if failure is not None:
                raise failure
        finally:
            for name in ("private", "public"):
                if (self.root / name).exists():
                    shutil.rmtree(self.root / name)

    def dump(self):
        start = time.monotonic()
        data = billing_mysql.dump(self.mysql)
        self.times["dump"] = time.monotonic() - start
        return data

    def files(self):
        if self.state(APP)["Running"] or self.state(WEB)["Running"]:
            raise RuntimeError("Active writer")
        private, public = self.root / "private", self.root / "public"
        for folder, subtree in [(private, "storage/app"), (public, "public/logo")]:
            if folder.exists():
                raise FileExistsError("Stale billing files")
            docker("cp", self.ids[APP] + ":/var/www/app/" + subtree, str(folder))
        return private, public

    def restart(self):
        self.stop()
        docker("restart", self.ids[DB])
        self.ready(DB)
        self.resume()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            for cid in reversed(self.ids.values()):
                docker("rm", "-fv", cid, optional=True)
            remaining = docker("ps", "-aq", "--no-trunc").decode().splitlines()
            if set(remaining).intersection(self.ids.values()):
                raise RuntimeError("Lab cleanup incomplete")
            self.journal.unlink(missing_ok=True)
        finally:
            shutil.rmtree(self.root)
