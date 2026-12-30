"""Exercise the independent billing oracle without starting the billing stack."""

import hashlib
import json

import pytest

from tests.integration.billing_records import attachment, seed, verify


def evidence(revision: int) -> dict[str, object]:
    total = 123.25 if revision == 1 else 487.75
    return {
        "client": "Lab Freight",
        "invoice": "HB-2026-001",
        "currency": "SGD",
        "amount": total,
        "calculated": total,
        "revision": "A" if revision == 1 else "B",
        "sha256": hashlib.sha256(attachment(revision)).hexdigest(),
    }


@pytest.mark.parametrize("revision", [1, 2])
def test_verification_uses_external_oracle(revision: int) -> None:
    def read(php: str) -> bytes:
        assert php.startswith("<?php")
        assert attachment(revision).decode() not in php
        assert evidence(revision)["sha256"] not in php
        return json.dumps(evidence(revision)).encode()

    verify(read, revision)
    assert len(attachment(1)) == len(attachment(2))
    assert attachment(1) != attachment(2)


@pytest.mark.parametrize(
    "field", ["client", "invoice", "currency", "amount", "calculated", "revision", "sha256"]
)
def test_mixed_restore_never_passes(field: str) -> None:
    result = evidence(2)
    result[field] = evidence(1)["sha256"] if field == "sha256" else "unexpected"
    with pytest.raises(ValueError):
        verify(lambda _: json.dumps(result).encode(), 2)


def test_wrong_key_or_missing_document_is_an_opaque_failure() -> None:
    def unavailable(_: str) -> bytes:
        raise RuntimeError("private-lab-output")

    with pytest.raises(ValueError) as failure:
        verify(unavailable, 1)
    assert "private-lab-output" not in str(failure.value)
    for command in (seed, verify):
        with pytest.raises(ValueError):
            command(lambda _: pytest.fail("unexpected PHP call"), 3)
