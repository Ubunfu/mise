"""Write Mise's OpenAPI spec to openapi.json at the repo root.

FastAPI builds the spec from the routes and request models in ``mise/app.py``
and the response models in ``mise/schemas.py``;
the running app serves it at /api/openapi.json and the explorer at /api/docs.
The copy in the repo is for reading and diffing, and a test fails when it no
longer matches the code. Regenerate it with::

    python -m mise.openapi
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SPEC_PATH = Path(__file__).resolve().parent.parent / "openapi.json"


def build_spec() -> dict:
    """The spec as the app serves it, built without touching Mealie or disk."""
    from .app import create_app
    from .barcodes import OpenFoodFacts
    from .config import Settings
    from .db import Database
    from .mealie import MealieClient

    settings = Settings(mealie_url="http://mealie.invalid", mealie_token="", db_path=":memory:", mqtt_host="")
    app = create_app(
        settings=settings,
        db=Database(":memory:"),
        mealie=MealieClient(settings.mealie_url, ""),
        start_sync=False,
        off=OpenFoodFacts(),
    )
    return app.openapi()


def render(spec: dict) -> str:
    return json.dumps(spec, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    SPEC_PATH.write_text(render(build_spec()), encoding="utf-8")
    print(f"Wrote {SPEC_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
