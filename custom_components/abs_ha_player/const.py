from __future__ import annotations

from homeassistant.components.media_player import MediaPlayerEntityFeature
from yarl import URL

DOMAIN = "abs_ha_player"
NAME = "ABS HA Player"

CONF_SERVER_URL = "server_url"
CONF_API_KEY = "api_key"
CONF_USER_ID = "user_id"
CONF_USERNAME = "username"
CONF_ENABLED_LIBRARIES = "enabled_libraries"
CONF_BOUND_SPEAKERS = "bound_speakers"

REQUIRED_SPEAKER_FEATURES = MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.PAUSE


def normalize_server_url(server_url: str) -> str:
    return server_url.strip().rstrip("/")


def build_unique_id(server_url: str, user_id: str) -> str:
    parsed = URL(normalize_server_url(server_url))
    host = (parsed.host or "").lower()
    port = parsed.port
    return f"{host}:{port}:{user_id}"


def build_entry_title(username: str, server_url: str) -> str:
    parsed = URL(normalize_server_url(server_url))
    host = parsed.host or server_url
    return f"{username} ({host})"
