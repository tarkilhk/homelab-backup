"""Fixed test-host command run inside a mount and network namespace."""

import json
import os
import sys
import time
from pathlib import Path
from uuid import UUID

sys.path.insert(0, "/lab")

from app.primary.exporter import Source, send_export
from tests import remote_dmz, remote_nas

service, source_id, pins, fault = sys.argv[1:]
for name, expected in json.loads(pins).items():
    info = (Path("/source") / name).lstat()
    if [info.st_dev, info.st_ino] != expected:
        raise ValueError("Wrong fixture mount")
source = Source(service=service, version="fixture-1", source_id=UUID(source_id))
control = None if service == "calcom" else Path("/control")


def snapshot():
    if fault == "stall":
        with Path("/control/attempts").open("ab") as out:
            out.write(b"x")
        time.sleep(1.5)
    fixture = remote_nas if service in {"vaultwarden", "gitea"} else remote_dmz
    return fixture.export(Path("/source"), service)


class Disconnect:
    def write(self, data):
        if data.startswith(b"{"):
            return sys.stdout.buffer.write(data)
        Path("/control/sent").write_text(fault)
        sys.stdout.buffer.write(data[: len(data) // 2] if fault == "truncate" else data)
        sys.stdout.buffer.flush()
        os._exit(0 if fault == "truncate" else 1)


out = Disconnect() if fault in {"truncate", "exit"} else sys.stdout.buffer
send_export(source, os.getenv("SSH_ORIGINAL_COMMAND", ""), snapshot, out, control=control)
