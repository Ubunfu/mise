"""Entry point: ``uvicorn mise.main:app``."""

import sys

from .app import create_app
from .config import ConfigError
from .db import DataDirError

try:
    app = create_app()
except (DataDirError, ConfigError) as e:
    # One readable line in the container log instead of a traceback.
    print(f"ERROR: {e}", file=sys.stderr, flush=True)
    sys.exit(1)
