"""Main FastAPI entry point for Homelab Backup (Plan 026 service-first control server)."""

from __future__ import annotations

import os
from pathlib import Path

from app.control.server import create_server_app
from app.core.logging import setup_logging

setup_logging()

# Distinct control-catalog filename preserves any existing legacy homelab_backup.db untouched.
_DEFAULT_DB_PATH = Path(os.getenv("HB_CONTROL_DB_PATH", "/app/db/homelab_backup_control.db"))
app = create_server_app(_DEFAULT_DB_PATH)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False)
