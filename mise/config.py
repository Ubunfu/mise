from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    mealie_url: str = field(default_factory=lambda: os.environ.get("MEALIE_URL", "http://mealie:9000").rstrip("/"))
    mealie_token: str = field(default_factory=lambda: os.environ.get("MEALIE_TOKEN", ""))
    """Mise's own Mealie API token, for background work (polling, put-away)."""
    db_path: str = field(default_factory=lambda: os.environ.get("MISE_DB_PATH", "/data/mise.db"))
    shopping_list_id: str = field(default_factory=lambda: os.environ.get("MISE_SHOPPING_LIST_ID", ""))
    """Default Mealie shopping list for shortfalls. Empty: use the only list, or ask."""
    session_cache_seconds: int = field(default_factory=lambda: int(os.environ.get("MISE_SESSION_CACHE_SECONDS", "600")))


def get_settings() -> Settings:
    return Settings()
