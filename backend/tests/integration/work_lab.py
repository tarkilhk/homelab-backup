"""Disposable applications on a dedicated, disconnected rootless Docker engine."""

from __future__ import annotations

import importlib
import json
import re
import time
from datetime import datetime, timezone
from types import ModuleType
from uuid import uuid4

from tests.integration.billing_lab import docker

SCOPES = ("calcom", "gitea-docker", "gitea-nas", "standard_notes", "paperless", "monica", "speakr")


def work_recipe(scope: str) -> ModuleType:
    if scope not in SCOPES:
        raise PermissionError("Unknown work drill")
    return importlib.import_module("tests.integration.work_" + scope.split("-")[0])


class Lab:
    def __init__(self, pins: tuple[str, ...]):
        self.identity = uuid4()
        self.pins = pins
        self.ids: list[str] = []
        self.volumes: list[str] = []
        self._cut: datetime | None = None

    def cut(self) -> None:
        if self._cut:
            raise ValueError("Expected a single source cut")
        self._cut = datetime.now(timezone.utc)

    def require_cut(self) -> datetime:
        if not self._cut:
            raise ValueError("Source cut missing")
        return self._cut

    def volume(self) -> str:
        name = f"hb-{self.identity.hex}-{len(self.volumes)}"
        docker("volume", "create", name)
        self.volumes.append(name)
        return name

    def run(self, image: str, *options: str, command: tuple[str, ...] = ()) -> str:
        if image not in self.pins or not re.fullmatch("sha256:[0-9a-f]{64}", image):
            raise ValueError("Unexpected software")
        if len(options) % 2:
            raise ValueError("Expected option pairs")
        for option, arg in zip(options[::2], options[1::2]):
            if option not in {"-e", "--entrypoint", "--user", "-v", "--workdir"}:
                raise ValueError("Unexpected container option")
            if option == "-v" and arg.split(":")[0] not in self.volumes:
                raise ValueError("Expected fixture volume")
        network = "container:" + self.ids[0] if self.ids else "none"
        cid: str = (
            docker(
                "create",
                "--pull",
                "never",
                "--network",
                network,
                "--label",
                "hb.work=" + self.identity.hex,
                "--no-healthcheck",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "384",
                *options,
                image,
                *command,
            )
            .decode()
            .strip()
        )
        self.ids.append(cid)
        state = json.loads(docker("inspect", cid))[0]
        if (
            state["Image"] != image
            or state["HostConfig"]["NetworkMode"] != network
            or state["HostConfig"]["PortBindings"]
            or state["HostConfig"]["Privileged"]
            or any(m["Type"] != "volume" for m in state["Mounts"])
        ):
            raise ValueError("Unexpected application isolation")
        self.start(cid)
        return cid

    def _owned(self, cid: str) -> str:
        if cid not in self.ids:
            raise ValueError("Unbound container")
        return cid

    def exec(
        self,
        cid: str,
        *args: str,
        data: bytes = b"",
        user: str | None = None,
        optional: bool = False,
    ) -> bytes:
        target = self._owned(cid)
        try:
            result: bytes = docker(
                "exec", "-i", *(["-u", user] if user else []), target, *args, data=data
            )
            return result
        except RuntimeError:
            if optional:
                return b""
            raise

    def wait(self, cid: str, *args: str, user: str | None = None, timeout: float = 90) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.exec(cid, *args, user=user)
                return
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Application readiness failed") from None
                time.sleep(0.5)

    def stop(self, cid: str) -> None:
        docker("stop", "-t", "30", self._owned(cid))
        if docker("inspect", "--format", "{{.State.ExitCode}}", cid).strip() == b"137":
            raise RuntimeError("Writer did not stop cleanly")

    def start(self, cid: str) -> None:
        docker("start", self._owned(cid))

    def restart(self, cid: str) -> None:
        self.stop(cid)
        self.start(cid)

    def __enter__(self) -> Lab:
        security = json.loads(docker("info", "--format", "{{json .SecurityOptions}}"))
        if "name=rootless" not in security:
            raise ValueError("Rootless lab required")
        return self

    def __exit__(self, *_: object) -> None:
        for cid in reversed(self.ids):
            docker("rm", "-fv", cid, optional=True)
        for name in self.volumes:
            docker("volume", "rm", name, optional=True)
        if (
            docker("ps", "-aq", "--filter", "label=hb.work=" + self.identity.hex).strip()
            or docker("volume", "ls", "-q", "--filter", "name=hb-" + self.identity.hex).strip()
        ):
            raise RuntimeError(f"Fixture cleanup failed for {self.identity.hex}")
