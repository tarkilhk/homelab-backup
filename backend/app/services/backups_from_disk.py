"""Service for scanning and discovering backup artifacts on disk."""

from __future__ import annotations

import os
import re
import stat
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from sqlalchemy.orm import Session

from app.core.plugins.loader import list_plugins
from app.core.plugins.sidecar import read_backup_sidecar
from app.services.storage import repository_root


class BackupFromDisk:
    """Represents a backup artifact found on disk."""

    def __init__(
        self,
        *,
        artifact_path: str,
        target_slug: Optional[str] = None,
        date: Optional[str] = None,
        plugin_name: Optional[str] = None,
        file_size: int,
        modified_at: str,
        metadata_source: str = "inferred",  # "sidecar" or "inferred"
    ):
        self.artifact_path = artifact_path
        self.target_slug = target_slug
        self.date = date
        self.plugin_name = plugin_name
        self.file_size = file_size
        self.modified_at = modified_at
        self.metadata_source = metadata_source


class BackupsFromDiskService:
    """Service for scanning backup directory and discovering artifacts on disk."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def scan_backups(
        self,
        *,
        backup_base_path: Optional[str] = None,
    ) -> List[BackupFromDisk]:
        """Scan the verified backup repository and return finalized backup artifacts on disk.

        Raises OSError / RepositoryError / PermissionError if the repository identity
        cannot be verified or if any directory or file cannot be read during the scan.
        Never silently returns partial results on midway permission or I/O failures.
        """
        root = repository_root(Path(backup_base_path) if backup_base_path is not None else None)
        known_plugins = {plugin["key"] for plugin in list_plugins()}

        artifacts: List[BackupFromDisk] = []

        # Walk the directory structure: <root>/<target_slug>/<YYYY-MM-DD>/...
        for target_slug_dir in root.iterdir():
            if target_slug_dir.is_symlink() or not target_slug_dir.is_dir():
                continue

            target_slug = target_slug_dir.name

            # Skip hidden directories and special directories
            if target_slug.startswith("."):
                continue

            for date_dir in target_slug_dir.iterdir():
                if date_dir.is_symlink() or not date_dir.is_dir():
                    continue

                date_str = date_dir.name
                # Validate date format YYYY-MM-DD
                if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
                    continue

                # Scan for artifact files in this date directory
                for file_path in date_dir.iterdir():
                    if file_path.is_symlink() or not file_path.is_file():
                        continue

                    # Skip sidecar files and hidden files
                    if file_path.name.endswith(".meta.json") or file_path.name.startswith("."):
                        continue

                    artifact_path = str(file_path)

                    # Fail loudly on stat errors rather than silently dropping unreadable files
                    stat_result = file_path.stat(follow_symlinks=False)
                    file_size = stat_result.st_size
                    modified_at = datetime.fromtimestamp(stat_result.st_mtime).isoformat()

                    if file_size <= 0:
                        continue

                    # Check sidecar readability explicitly so permission errors are never swallowed
                    sidecar_path = Path(f"{artifact_path}.meta.json")
                    try:
                        sidecar_stat = sidecar_path.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if (
                        not stat.S_ISREG(sidecar_stat.st_mode)
                        or not 0 < sidecar_stat.st_size <= 4 * 1024 * 1024
                    ):
                        continue
                    if not os.access(sidecar_path, os.R_OK):
                        raise PermissionError(f"Sidecar is not readable: {sidecar_path.name}")

                    # A sidecar is untrusted input. Never echo arbitrary metadata.
                    sidecar_data = read_backup_sidecar(artifact_path)
                    if (
                        sidecar_data
                        and sidecar_data.get("artifact_path") == artifact_path
                        and sidecar_data.get("target_slug") == target_slug
                        and isinstance(sidecar_data.get("plugin_name"), str)
                        and sidecar_data["plugin_name"] in known_plugins
                    ):
                        artifacts.append(
                            BackupFromDisk(
                                artifact_path=artifact_path,
                                target_slug=target_slug,
                                date=date_str,
                                plugin_name=sidecar_data["plugin_name"],
                                file_size=file_size,
                                modified_at=modified_at,
                                metadata_source="sidecar",
                            )
                        )

        return artifacts
