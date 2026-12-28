from __future__ import annotations

import os
import ssl
from dataclasses import dataclass, field


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    mealie_url: str = field(default_factory=lambda: os.environ.get("MEALIE_URL", "http://mealie:9000").rstrip("/"))
    mealie_token: str = field(default_factory=lambda: os.environ.get("MEALIE_TOKEN", ""))
    """Mise's own Mealie API token, for background work (polling, put-away)."""
    db_path: str = field(default_factory=lambda: os.environ.get("MISE_DB_PATH", "/data/mise.db"))
    shopping_list_id: str = field(default_factory=lambda: os.environ.get("MISE_SHOPPING_LIST_ID", ""))
    """Default Mealie shopping list for shortfalls. Empty: use the only list, or ask."""
    mealie_verify_tls: bool = field(
        default_factory=lambda: os.environ.get("MEALIE_VERIFY_TLS", "true").strip().lower() not in ("false", "0", "no", "off")
    )
    """Set MEALIE_VERIFY_TLS=false to accept any certificate from Mealie, such as a self-signed one."""
    mealie_ca_file: str = field(default_factory=lambda: os.environ.get("MEALIE_CA_FILE", ""))
    """PEM file of a certificate (or CA) to trust for Mealie. Safer than turning verification off."""
    poll_seconds: int = field(default_factory=lambda: int(os.environ.get("MISE_POLL_SECONDS", "60")))
    """How often to check Mealie for "I Made This" and checked-off list items. 0 turns it off."""
    trim_lists: bool = field(
        default_factory=lambda: os.environ.get("MISE_TRIM_LISTS", "true").strip().lower() not in ("false", "0", "no", "off")
    )
    """Take what you have enough of off recipes added to a list from Mealie. MISE_TRIM_LISTS=false turns it off."""
    session_cache_seconds: int = field(default_factory=lambda: int(os.environ.get("MISE_SESSION_CACHE_SECONDS", "600")))

    kroger_client_id: str = field(default_factory=lambda: os.environ.get("KROGER_CLIENT_ID", "").strip())
    """Your own app's keys from developer.kroger.com. Empty: no Shop tab."""
    kroger_client_secret: str = field(default_factory=lambda: os.environ.get("KROGER_CLIENT_SECRET", "").strip())

    mqtt_host: str = field(default_factory=lambda: os.environ.get("MQTT_HOST", "").strip())
    """MQTT broker (Mosquitto) for Home Assistant. Empty: Home Assistant support is off."""
    mqtt_port: int = field(default_factory=lambda: int(os.environ.get("MQTT_PORT", "1883")))
    mqtt_username: str = field(default_factory=lambda: os.environ.get("MQTT_USERNAME", ""))
    mqtt_password: str = field(default_factory=lambda: os.environ.get("MQTT_PASSWORD", ""))
    mqtt_tls: bool = field(
        default_factory=lambda: os.environ.get("MQTT_TLS", "false").strip().lower() in ("true", "1", "yes", "on")
    )
    mqtt_discovery_prefix: str = field(default_factory=lambda: os.environ.get("MQTT_DISCOVERY_PREFIX", "homeassistant"))
    mqtt_topic: str = field(default_factory=lambda: os.environ.get("MQTT_TOPIC", "mise"))


    @property
    def mealie_verify(self) -> bool | ssl.SSLContext:
        """What to pass to httpx as ``verify`` for calls to Mealie."""
        if self.mealie_ca_file:
            try:
                return ssl.create_default_context(cafile=self.mealie_ca_file)
            except (OSError, ssl.SSLError) as e:
                raise ConfigError(f"MEALIE_CA_FILE={self.mealie_ca_file} can't be loaded as a PEM certificate: {e}") from e
        return self.mealie_verify_tls


def get_settings() -> Settings:
    return Settings()
