from __future__ import annotations

from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.profiles import ProfileRef, resolve, bound_source, probe
from app.models import Group, Job, Tag, Target, TargetRun, TargetTag, slugify




class TargetDeletionConflictError(RuntimeError):
    """Raised when deleting a target is refused because linked run history exists."""


class TargetService:
    """Target operations per spec.

    - create: unique name; slug via model; auto-tag create/reuse; link TargetTag(origin='AUTO', is_auto_tag=True);
      optional group_id propagation adds GROUP-origin rows for group's tags.
    - rename: update target.name; sync auto-tag display_name (which updates slug); reject if normalized name collides with another tag.
    - move/remove group: adjust only GROUP-origin rows.
    """

    def __init__(self, db: Session) -> None:
        self.db = db

    def list_targets(self) -> list[Target]:
        # Return plain targets; schedule data is provided by a separate endpoint
        return self.db.query(Target).all()

    def list_enabled_job_names_for_target(self, target_id: int) -> list[str]:
        """Return names of enabled jobs that apply to this target via tags."""
        rows = (
            self.db.query(Job.name)
            .join(TargetTag, TargetTag.tag_id == Job.tag_id)
            .filter(TargetTag.target_id == target_id, Job.enabled.is_(True))
            .all()
        )
        # Deduplicate while preserving order alphabetically for determinism
        names = sorted({name for (name,) in rows})
        return names

    def get(self, target_id: int) -> Optional[Target]:
        return self.db.get(Target, target_id)

    def create(
        self,
        *,
        name: str,
        profile_id: str,
        group_id: Optional[int] = None,
    ) -> Target:
        profile = resolve(profile_id)
        target = Target(
            name=name,
            slug=slugify(name),
            plugin_name=profile.plugin_name,
            plugin_config_json=ProfileRef(profile_id=profile_id).model_dump_json(),
            group_id=group_id,
        )
        self.db.add(target)
        self.db.flush()  # assigns target.id and slug

        # Auto-tag: create or reuse Tag with slugified name of target
        slug_str = slugify(name)
        tag = self.db.query(Tag).filter(Tag.slug == slug_str).one_or_none()
        if tag is None:
            tag = Tag(display_name=name)
            self.db.add(tag)
            self.db.flush()

        # Link TargetTag AUTO idempotently
        exists = (
            self.db.query(TargetTag.id)
            .filter(
                TargetTag.target_id == target.id,
                TargetTag.tag_id == tag.id,
                TargetTag.origin == "AUTO",
            )
            .first()
            is not None
        )
        if not exists:
            self.db.add(
                TargetTag(
                    target_id=target.id,
                    tag_id=tag.id,
                    origin="AUTO",
                    is_auto_tag=True,
                )
            )

        # Optional group propagation
        if group_id is not None:
            group = self.db.get(Group, group_id)
            if group is None:
                raise KeyError("group_not_found")
            group_tag_ids = [gt.tag_id for gt in group.group_tags]
            for tag_id in group_tag_ids:
                exists = (
                    self.db.query(TargetTag.id)
                    .filter(
                        TargetTag.target_id == target.id,
                        TargetTag.tag_id == tag_id,
                        TargetTag.origin == "GROUP",
                        TargetTag.source_group_id == group_id,
                    )
                    .first()
                    is not None
                )
                if not exists:
                    self.db.add(
                        TargetTag(
                            target_id=target.id,
                            tag_id=tag_id,
                            origin="GROUP",
                            source_group_id=group_id,
                        )
                    )

        self.db.commit()
        self.db.refresh(target)
        return target

    def update(self, target_id: int, *, name: str | None = None, profile_id: str | None = None) -> Target:
        target = self.db.get(Target, target_id)
        if target is None:
            raise KeyError("target_not_found")
        if profile_id is not None:
            profile = resolve(profile_id)
            target.plugin_name = profile.plugin_name
            target.plugin_config_json = ProfileRef(profile_id=profile_id).model_dump_json()
        if name is not None and name != target.name:
            return self.rename(target_id, name)
        self.db.add(target)
        self.db.commit()
        self.db.refresh(target)
        return target

    def delete(self, target_id: int) -> None:
        target = self.db.get(Target, target_id)
        if target is None:
            raise KeyError("target_not_found")
        has_history = (
            self.db.query(TargetRun.id).filter(TargetRun.target_id == target.id).first()
            is not None
        )
        if has_history:
            raise TargetDeletionConflictError(
                "Cannot delete target with linked run history; target deletion with history is "
                "temporarily disabled to preserve backup history"
            )
        self.db.delete(target)
        self.db.commit()

    def rename(self, target_id: int, new_name: str) -> Target:
        target = self.db.get(Target, target_id)
        if target is None:
            raise KeyError("target_not_found")

        # Collision check: if another tag exists with this slug and it's not the target's own auto-tag
        slug_str = slugify(new_name)
        existing_tag = self.db.query(Tag).filter(Tag.slug == slug_str).one_or_none()

        # Find target's current auto-tag (origin AUTO)
        auto_tt = (
            self.db.query(TargetTag)
            .filter(
                TargetTag.target_id == target_id,
                TargetTag.origin == "AUTO",
            )
            .one_or_none()
        )
        if existing_tag is not None and (auto_tt is None or existing_tag.id != auto_tt.tag_id):
            raise IntegrityError("auto_tag_name_collision", params=None, orig=None)  # type: ignore[arg-type]

        # Update target name
        target.name = new_name
        self.db.flush()

        # Ensure an auto-tag exists; update its display_name to new_name
        if auto_tt is None:
            # Should not happen normally; create one
            tag = existing_tag or Tag(display_name=new_name)
            if tag.id is None:
                self.db.add(tag)
                self.db.flush()
            self.db.add(
                TargetTag(target_id=target.id, tag_id=tag.id, origin="AUTO", is_auto_tag=True)
            )
        else:
            persisted_tag = self.db.get(Tag, auto_tt.tag_id)
            assert persisted_tag is not None
            persisted_tag.display_name = new_name  # validator updates slug

        self.db.commit()
        self.db.refresh(target)
        return target

    async def test_connectivity(self, target_id: int) -> dict:
        target = self.db.get(Target, target_id)
        if target is None:
            raise KeyError("target_not_found")
        return await probe(bound_source(target.plugin_name, target.plugin_config_json))

    def move_to_group(self, target_id: int, group_id: int) -> Target:
        target = self.db.get(Target, target_id)
        if target is None:
            raise KeyError("target_not_found")
        group = self.db.get(Group, group_id)
        if group is None:
            raise KeyError("group_not_found")

        prev_group_id = target.group_id
        target.group_id = group_id
        self.db.flush()

        # Remove previous GROUP-origin rows
        if prev_group_id is not None and prev_group_id != group_id:
            self.db.query(TargetTag).filter(
                TargetTag.target_id == target.id,
                TargetTag.origin == "GROUP",
                TargetTag.source_group_id == prev_group_id,
            ).delete(synchronize_session=False)

        # Add new group's tags
        tag_ids = [gt.tag_id for gt in group.group_tags]
        existing_tt = {
            (tt.tag_id, tt.origin, tt.source_group_id)
            for tt in self.db.query(TargetTag)
            .filter(
                TargetTag.target_id == target.id,
                TargetTag.origin == "GROUP",
                TargetTag.source_group_id == group_id,
            )
            .all()
        }
        for tag_id in tag_ids:
            key = (tag_id, "GROUP", group_id)
            if key not in existing_tt:
                self.db.add(
                    TargetTag(
                        target_id=target.id,
                        tag_id=tag_id,
                        origin="GROUP",
                        source_group_id=group_id,
                    )
                )

        self.db.commit()
        self.db.refresh(target)
        return target

    def remove_from_group(self, target_id: int) -> Target:
        target = self.db.get(Target, target_id)
        if target is None:
            raise KeyError("target_not_found")
        if target.group_id is None:
            return target
        gid = target.group_id
        target.group_id = None
        self.db.flush()
        self.db.query(TargetTag).filter(
            TargetTag.target_id == target.id,
            TargetTag.origin == "GROUP",
            TargetTag.source_group_id == gid,
        ).delete(synchronize_session=False)
        self.db.commit()
        self.db.refresh(target)
        return target
