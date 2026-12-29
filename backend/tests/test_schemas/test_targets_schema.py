from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.schemas import Target, TargetCreate, TargetUpdate


def test_target_create_schema() -> None:
    data = {
        "name": "Pi-hole",
        "profile_id": "pihole-lab",
    }
    target = TargetCreate(**data)
    assert target.name == "Pi-hole"
    assert target.profile_id == "pihole-lab"
    with pytest.raises(ValidationError):
        TargetCreate.model_validate({**data, "plugin_config_json": "{}"})


def test_target_update_schema() -> None:
    update = TargetUpdate(name="New Name")
    assert update.name == "New Name"
    assert update.profile_id is None


def test_target_response_schema() -> None:
    now = datetime.now(timezone.utc)
    data = {
        "id": 1,
        "name": "Pi-hole",
        "slug": "pihole",
        "plugin_name": "pihole",
        "configured": True,
        "profile_id": "pihole-lab",
        "plugin_config_json": "private",
        "created_at": now,
        "updated_at": now,
    }
    target = Target(**data)
    assert target.id == 1
    assert target.configured and "private" not in target.model_dump_json()
    assert target.created_at == now


def test_invalid_target_data_validation() -> None:
    with pytest.raises(ValidationError):
        # Missing profile should raise in TargetCreate
        TargetCreate(name="X")  # type: ignore[call-arg]
