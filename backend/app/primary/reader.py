"""Bounded offline verification and create-only extraction."""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Callable
from pathlib import Path

from .billing import files, lab_plan, validate_dump
from .exporter import HEADER_LIMIT, MEMBER, Export, Source
from .manifest import Manifest, Plan
from .restic import Store

Read = Callable[[str, int], bytes]


def read_export(store: Store, source: Source, sid: str, digest: str) -> bytes:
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


def verify_export_stream(store: Store, source: Source, sid: str, digest: str) -> None:
    """Stream-verify an export snapshot without buffering multi-hundred-MiB payloads in RAM."""
    if not hasattr(store, "verify_member_stream"):
        read_export(store, source, sid, digest)
        return
    store.check_identity()
    manifest = Export.decode(store.read(sid, "manifest.json", HEADER_LIMIT), source)
    if manifest.digest != digest:
        raise ValueError("Selected backup does not match")
    sidecar = manifest.sidecar()
    if store.read(sid, sidecar.metadata_path, HEADER_LIMIT) != sidecar.model_dump_json().encode():
        raise ValueError("Unexpected export metadata")
    store.verify_member_stream(
        sid,
        MEMBER,
        expected_size=manifest.size_bytes,
        expected_sha256=manifest.sha256,
    )
    store.check_identity()


def inspect_snapshot(plan: Plan, read: Read) -> Manifest:
    manifest = Manifest.decode(read("manifest.json", 1024 * 1024), plan)
    return manifest


def verify_members(manifest: Manifest, read: Read, destination: Path | None = None) -> None:
    billing: dict[str, bytes] = {}
    for member in manifest.members:
        raw = read(member.metadata_path, 16384)
        if raw != member.model_dump_json().encode():
            raise ValueError("Substituted sidecar")
        content = read(member.member_path, member.size_bytes)
        if (
            len(content) != member.size_bytes
            or hashlib.sha256(content).hexdigest() != member.sha256
        ):
            raise ValueError("Member bytes differ")
        billing[member.member_path] = content
        if destination is not None:
            path = destination / member.member_path
            path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
            with os.fdopen(
                os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
            ) as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())

    validate_dump(billing["data/database.sql"])
    files.validate(
        billing["data/private.bin"], billing["data/public.bin"], billing["data/inventory.json"]
    )


def extract(plan: Plan, read: Read, output: Path, expected_digest: str) -> Manifest:
    manifest = inspect_snapshot(plan, read)
    if manifest.digest != expected_digest:
        raise ValueError("Point changed since selection")
    if (
        not output.is_absolute()
        or output.parent.resolve(strict=True) != output.parent
        or output.name in ("", "..", ".")
    ):
        raise ValueError("Unsafe extraction location")
    output.mkdir(mode=0o700)
    try:
        verify_members(manifest, read, output)
        data = output / "data"
        files.unpack(
            (data / "private.bin").read_bytes(),
            (data / "public.bin").read_bytes(),
            (data / "inventory.json").read_bytes(),
            output / "assets",
        )
    except BaseException:
        shutil.rmtree(output)
        raise
    return manifest


def restore(store: Store, snapshot_id: str, digest: str, key: bytes, output: Path) -> Manifest:
    """Recover exactly the chosen point. An older point is never silently substituted."""
    return extract(
        lab_plan(key), lambda name, limit: store.read(snapshot_id, name, limit), output, digest
    )


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Extract a verified billing point into a new private directory."
    )
    for name in ("repository", "password-file", "app-key", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("repository-id", "snapshot-id", "manifest-digest"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--binary", type=Path, default=Path("/usr/local/bin/restic"))
    args = parser.parse_args()
    try:
        store = Store(args.repository, args.password_file, args.repository_id, args.binary)
        manifest = restore(
            store, args.snapshot_id, args.manifest_digest, args.app_key.read_bytes(), args.output
        )
    except (ValueError, OSError, RuntimeError, RecursionError):
        print("Recovery blocked. Check the selected point, keys, storage and empty destination.")
        return 2
    print(f"Verified billing capture {manifest.capture_id} from {manifest.cut_time.isoformat()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
