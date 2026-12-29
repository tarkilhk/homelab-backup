"""Synthetic MySQL process boundary. The parent billing drill exercises the pinned image."""

from __future__ import annotations

from uuid import uuid4

import pytest

from tests.integration.billing_mysql import barrier, dump, restore

SQL = (
    b"-- MySQL dump 10.13  Distrib 8.4.13, for Linux (x86_64)\n"
    b"-- Host: localhost    Database: ninja\n"
    b"CREATE TABLE `clients` (id int);\nCREATE TABLE `documents` (id int);\nCREATE TABLE `invoices` (\n  `id` int\n) ENGINE=InnoDB;\n"
    b"INSERT INTO `invoices` VALUES (42);\n"
    b"-- Dump completed on 2026-10-01 12:34:56\n"
)


class Lab:
    def __init__(self, *, empty: bool = False) -> None:
        self.identity = str(uuid4())
        self.fenced = False
        self.tables = b"" if empty else b"clients\ndocuments\ninvoices\n"
        self.stamp = 0
        self.safe = 1
        self.output = SQL
        self.imported = False
        self.dumped = False

    def __call__(self, argv: tuple[str, ...], data: bytes) -> bytes:
        command = " ".join(argv)
        if "mysqldump" in command:
            if "--version" in command:
                return b"mysqldump  Ver 8.4.13 for Linux on x86_64 (MySQL Community Server - GPL)\n"
            assert self.fenced and "MYSQL_ROOT_PASSWORD" not in command
            assert all(
                option in command
                for option in (
                    "--single-transaction",
                    "--no-tablespaces",
                    "--set-gtid-purged=OFF",
                    "--skip-lock-tables",
                    "--skip-add-drop-table",
                    "--quick",
                    "--hex-blob",
                )
            )
            self.dumped = True
            return self.output
        if data.startswith(b"-- MySQL dump"):
            assert not self.tables and data == SQL
            assert "--binary-mode" in command and "--local-infile=0" in command
            assert "MYSQL_ROOT_PASSWORD" not in command
            self.imported = True
            self.tables = b"clients\ndocuments\ninvoices\n"
            return b""
        assert "MYSQL_ROOT_PASSWORD" in command
        if b"SET GLOBAL super_read_only=ON" in data:
            self.fenced = True
            self.stamp += 1
            return b""
        if b"SET GLOBAL read_only=OFF" in data:
            self.fenced = False
            return b""
        if b"variables_info" in data:
            flag = int(self.fenced)
            return f"{self.identity}\t{flag}\t{flag}\t{self.stamp}\n".encode()
        assert all(
            word in data
            for word in (
                b"gtid_mode",
                b"SCHEMA_PRIVILEGES",
                b"InnoDB",
                b"TRIGGERS",
                b"ROUTINES",
                b"EVENTS",
                b"replication_connection_configuration",
            )
        )
        return f"8.4.13\t{self.safe}\n".encode() + self.tables


def test_database_fence_covers_combined_cut_and_empty_only_restore() -> None:
    source = Lab()
    with barrier(source):
        data = dump(source)
        assert source.fenced and source.dumped and data == SQL
    assert not source.fenced
    destination = Lab(empty=True)
    restore(destination, data)
    assert destination.imported
    with pytest.raises(ValueError):
        restore(destination, data)


def test_fence_is_observed_through_file_read_and_does_not_unlock_another_server() -> None:
    source = Lab()
    with pytest.raises(ValueError, match="fence changed"):
        with barrier(source):
            dump(source)
            source.stamp += 1
    assert not source.fenced

    with pytest.raises(ValueError):
        with barrier(source):
            source.identity = str(uuid4())
    assert source.fenced


def test_failure_to_confirm_resume_invalidates_the_combined_cut() -> None:
    source = Lab()

    def blocked(argv: tuple[str, ...], data: bytes) -> bytes:
        if b"SET GLOBAL read_only=OFF" in data:
            return b""
        return source(argv, data)

    with pytest.raises(ValueError):
        with barrier(blocked):
            dump(blocked)


@pytest.mark.parametrize("fault", ["preexisting", "unsafe", "missing_tables", "unfenced"])
def test_unapproved_source_fails_before_export(fault: str) -> None:
    source = Lab(empty=fault == "missing_tables")
    source.fenced = fault == "preexisting"
    source.safe = int(fault != "unsafe")
    with pytest.raises(ValueError):
        if fault == "unfenced":
            dump(source)
        else:
            with barrier(source):
                pytest.fail("Unsafe barrier")
    assert source.fenced == (fault == "preexisting")
    assert not source.dumped


@pytest.mark.parametrize(
    "payload",
    [SQL[:-30], SQL.replace(b"CREATE TABLE", b"DROP TABLE"), SQL.replace(b"invoices", b"other")],
)
def test_partial_or_mismatched_dump_resumes_writers(payload: bytes) -> None:
    source = Lab()
    source.output = payload
    with pytest.raises(ValueError):
        with barrier(source):
            dump(source)
    assert not source.fenced


def test_interrupted_file_capture_releases_fence() -> None:
    source = Lab()
    with pytest.raises(TimeoutError):
        with barrier(source):
            dump(source)
            raise TimeoutError
    assert not source.fenced
