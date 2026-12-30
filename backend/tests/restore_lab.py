"""Test-only disposable restore dispatcher kept strictly outside the application package.

Each instance binds to one fresh, empty disposable lab destination and refuses any
mismatched destination, reused container, or production target.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID


@dataclass(frozen=True)
class DisposableDestination:
    """In-memory binding for one disposable isolated restore lab."""

    destination_id: UUID
    plugin_name: str
    lab_identity_hex: str
    scope: str | None = None


class RestoreService:
    """Test-only dispatcher bound to one disposable fixture destination."""

    def __init__(self, *, lab_destination: DisposableDestination, artifact_root: Path) -> None:
        if not artifact_root.is_absolute():
            raise ValueError("Expected an absolute drill artifact root")
        self._destination = lab_destination
        self._artifact_root = artifact_root

    def _require_destination(self, destination_id: UUID) -> None:
        if destination_id != self._destination.destination_id:
            raise PermissionError("Restore requires the bound disposable lab destination")

    def restore_billing(self, destination_id: UUID, lab: Any) -> None:
        """Only the fresh, pre-bound billing lab consumes the detached reader output."""
        self._require_destination(destination_id)
        if (
            self._destination.plugin_name != "invoiceninja_composite"
            or lab.is_source
            or lab.ids
            or self._destination.lab_identity_hex != lab.identity.hex
        ):
            raise PermissionError("Expected the bound empty billing destination")
        lab.boot(
            (self._artifact_root / "data/database.sql").read_bytes(),
            self._artifact_root / "assets",
        )

    def restore_work(
        self, destination_id: UUID, lab: Any, scope: str, key: str, payload: bytes
    ) -> None:
        """Only the fresh, pre-bound work lab verifies an extracted export."""
        from tests.integration.work_lab import work_recipe

        self._require_destination(destination_id)
        if (
            self._destination.plugin_name != scope.split("-")[0]
            or self._destination.scope != scope
            or lab.ids
            or lab.volumes
            or self._destination.lab_identity_hex != lab.identity.hex
        ):
            raise PermissionError("Expected the bound empty work destination")
        recipe = work_recipe(scope)
        if recipe.PINS != lab.pins:
            raise PermissionError("Different recovery software")
        recipe.verify(lab, scope, key, payload)
