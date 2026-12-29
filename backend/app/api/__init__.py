from .backups import router as backups_router  # noqa: F401
from .groups import router as groups_router  # noqa: F401
from .jobs import router as jobs_router  # noqa: F401
from .metrics import router as metrics_router  # noqa: F401
from .plugins import router as plugins_router  # noqa: F401
from .runs import router as runs_router  # noqa: F401
from .tags import router as tags_router  # noqa: F401
from .targets import router as targets_router  # noqa: F401

"""API package exports for routers."""

from . import backups, health, jobs, runs, targets  # noqa: F401

"""API routers package."""
