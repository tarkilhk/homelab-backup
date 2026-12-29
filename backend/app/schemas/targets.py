from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.profiles import ID_PATTERN, ProfileError, ProfileRef, bound_source
from app.models.targets import Target as TargetModel

if TYPE_CHECKING:
    from .tags import Tag


class TargetBase(ProfileRef):
    name: str = Field(min_length=1, max_length=255)


class TargetCreate(TargetBase):
    pass


class TargetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, min_length=1, max_length=255)
    profile_id: str | None = Field(None, pattern=ID_PATTERN)

    @model_validator(mode="after")
    def valid_update(self) -> "TargetUpdate":
        if not self.model_fields_set or any(
            getattr(self, k) is None for k in self.model_fields_set
        ):
            raise ValueError("Provide a name or profile")
        return self


class Target(BaseModel):
    """Schema for Target responses (no legacy fields)."""

    id: int = Field(..., description="Unique identifier")
    name: str
    slug: str
    plugin_name: Optional[str] = None
    profile_id: str | None = None
    configured: bool
    group_id: Optional[int] = None
    created_at: datetime = Field(..., description="Creation timestamp")
    updated_at: datetime = Field(..., description="Last update timestamp")

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="before")
    @classmethod
    def project_target(cls, value: Any) -> Any:
        if not isinstance(value, TargetModel):
            return value
        try:
            profile_id = bound_source(value.plugin_name, value.plugin_config_json).profile_id
        except ProfileError:
            profile_id = None
        return {
            **{
                k: getattr(value, k)
                for k in (
                    "id",
                    "name",
                    "slug",
                    "plugin_name",
                    "group_id",
                    "created_at",
                    "updated_at",
                )
            },
            "profile_id": profile_id,
            "configured": profile_id is not None,
        }


class AddTagsToTarget(BaseModel):
    tag_names: List[str] = Field(
        ..., description="List of tag names to attach directly (create-if-missing)"
    )


class RemoveTagsFromTarget(BaseModel):
    tag_names: List[str] = Field(
        ..., description="List of tag names to remove (DIRECT origin only)"
    )


class TargetTagWithOrigin(BaseModel):
    tag: "Tag"
    origin: Literal["AUTO", "DIRECT", "GROUP"]
    source_group_id: Optional[int] = None
