"""Create and independently verify local, untagged recovery image archives."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO

FORMAT = "homelab-backup-offline-kit-1"
FILES = ("offline_kit.py", "OFFLINE-KIT.md")
ROLE = re.compile(r"[a-z][a-z0-9_-]{0,62}")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")


def _docker(
    operation: str, *args: str, source: BinaryIO | None = None, output: BinaryIO | None = None
) -> bytes:
    host = os.environ.get("DOCKER_HOST", "")
    if not host.startswith("unix:///") or Path(host[7:]).resolve() == Path("/run/docker.sock"):
        raise ValueError("A local Docker socket is required")
    try:
        result = subprocess.run(
            ["docker", "--host", host, "image", operation, *args],
            env={"PATH": os.environ.get("PATH", os.defpath)},
            stdin=source if source else subprocess.DEVNULL,
            stdout=output if output else subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=900,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError(f"Local Docker image {operation} failed") from None
    return result.stdout or b""


def _inspect(ref: str) -> str:
    image = _docker("inspect", "--format", "{{.Id}}", "--", ref).decode("ascii").strip()
    if not IMAGE.fullmatch(image):
        raise ValueError("Expected one exact local image ID")
    return image


def _digest(file: BinaryIO) -> str:
    if not os.fstat(file.fileno()).st_size:
        raise ValueError("Empty kit file")
    file.seek(0)
    digest = hashlib.sha256()
    while chunk := file.read(1024 * 1024):
        digest.update(chunk)
    file.seek(0)
    return digest.hexdigest()


def create(root: Path, specs: list[str]) -> str:
    refs = {}
    for spec in specs:
        role, _, ref = spec.partition("=")
        if not ROLE.fullmatch(role) or role in refs or not ref or ref.startswith("-"):
            raise ValueError("Expected unique role=local-image arguments")
        refs[role] = ref
    if "reader" not in refs:
        raise ValueError("Missing reader image")

    root.mkdir(mode=0o700)
    files = {}
    script = Path(__file__).resolve()
    for source in (script, script.parents[2] / "docs" / FILES[1]):
        with (root / source.name).open("x+b") as file:
            file.write(source.read_bytes())
            file.flush()
            os.fsync(file.fileno())
            files[source.name] = _digest(file)
    images = {}
    for role, ref in refs.items():
        image = _inspect(ref)
        with (root / f"{role}.tar").open("x+b") as file:
            _docker("save", image, output=file)
            file.flush()
            os.fsync(file.fileno())
            images[role] = {"id": image, "sha256": _digest(file)}

    index = {"format": FORMAT, "files": files, "images": images}
    raw = json.dumps(index, sort_keys=True, indent=2).encode() + b"\n"
    with (root / "index.json").open("xb") as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
    return hashlib.sha256(raw).hexdigest()


def _open(path: Path) -> BinaryIO:
    file = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
        file.close()
        raise ValueError("Expected a regular kit file")
    return file


def verify(root: Path, trusted: str, *, load: bool = False) -> dict[str, str]:
    with _open(root / "index.json") as file:
        raw = file.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or hashlib.sha256(raw).hexdigest() != trusted:
        raise ValueError("Untrusted kit index")
    index = json.loads(raw)
    images = index["images"]
    if index["format"] != FORMAT or set(index["files"]) != set(FILES) or "reader" not in images:
        raise ValueError("Invalid kit index")
    for name in FILES:
        with _open(root / name) as file:
            if _digest(file) != index["files"][name]:
                raise ValueError("Kit file digest mismatch")

    # Keep the verified descriptors through import. Never reopen by pathname.
    ids: dict[str, str] = {}
    with ExitStack() as stack:
        archives = {}
        for role, item in images.items():
            if not ROLE.fullmatch(role) or not IMAGE.fullmatch(item["id"]):
                raise ValueError("Invalid kit image entry")
            archive = stack.enter_context(_open(root / f"{role}.tar"))
            if _digest(archive) != item["sha256"]:
                raise ValueError("Image archive digest mismatch")
            archives[role] = archive
            ids[role] = item["id"]
        if load:
            for role, archive in archives.items():
                _docker("load", "--quiet", source=archive)
                if _inspect(ids[role]) != ids[role]:
                    raise ValueError("Loaded image ID mismatch")
    return ids


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("create", "verify", "import"):
        command = commands.add_parser(action)
        command.add_argument("kit", type=Path)
        if action == "create":
            command.add_argument("images", nargs="+", metavar="ROLE=LOCAL_IMAGE")
        else:
            command.add_argument("digest")
    args = parser.parse_args(argv)
    if args.action == "create":
        print(create(args.kit, args.images))
    else:
        print(
            json.dumps(verify(args.kit, args.digest, load=args.action == "import"), sort_keys=True)
        )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit(
            "Offline kit operation failed. Check the media, trusted digest and local image cache."
        )
