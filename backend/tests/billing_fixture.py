"""Disposable Invoice Ninja billing source fixture for isolated worker tests."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class Source:
    """In-memory cooperative Invoice Ninja source (SQL dump + private/public roots)."""

    def __init__(self, root: Path) -> None:
        self.private = root / "private"
        self.public = root / "public"
        self.private.mkdir(parents=True, exist_ok=True)
        self.public.mkdir(parents=True, exist_ok=True)
        self.count = 0
        self.online = True

    @contextmanager
    def drain(self) -> Iterator[None]:
        self.online = False
        self.count += 1
        try:
            yield
        finally:
            self.online = True

    def check(self) -> bool:
        return self.online

    def dump(self) -> bytes:
        assert not self.online
        return (
            b"-- MySQL dump 10.13\n"
            b"CREATE TABLE `clients` (id int);\n"
            b"CREATE TABLE `documents` (id int);\n"
            b"CREATE TABLE `invoices` (id int);\n"
            b"-- Dump completed on 2026-01-01 00:00:00\n"
        )

    def files(self) -> tuple[Path, Path]:
        return self.private, self.public
