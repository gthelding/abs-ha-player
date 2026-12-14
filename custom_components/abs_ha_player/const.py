from __future__ import annotations

from homeassistant.components.media_player import MediaPlayerEntityFeature
from yarl import URL

DOMAIN = "abs_ha_player"
NAME = "ABS HA Player"
CLIENT_VERSION = "0.2.1"
DATA_COORDINATOR = "coordinator"
ACTIVE_SESSIONS_STORAGE_VERSION = 1
ACTIVE_SESSIONS_STORAGE_KEY = f"{DOMAIN}.active_sessions"
ADOPTION_WAIT_TIMEOUT_SECONDS = 300.0
ADOPTION_MAX_AGE_SECONDS = 3600.0

CONF_SERVER_URL = "server_url"
CONF_API_KEY = "api_key"
CONF_USER_ID = "user_id"
CONF_USERNAME = "username"
CONF_ENABLED_LIBRARIES = "enabled_libraries"
CONF_BOUND_SPEAKERS = "bound_speakers"

REQUIRED_SPEAKER_FEATURES = MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.PAUSE

AGREEMENT_TOLERANCE_SECONDS = 5.0
SYNC_INTERVAL_SECONDS = 20
SEEK_THRESHOLD_SECONDS = 1.0
SEEK_LANDING_EARLY_TOLERANCE_SECONDS = 3.0
SEEK_LANDING_LATE_TOLERANCE_SECONDS = 10.0
SEEK_SETTLE_TIMEOUT_SECONDS = 15.0
TRACK_END_TOLERANCE_SECONDS = 5.0
PLAYING_WAIT_TIMEOUT_SECONDS = 35.0
SUPPORTED_MIME_TYPES = (
    "audio/mp4",
    "audio/mpeg",
    "audio/flac",
    "audio/ogg",
    "audio/aac",
    "audio/opus",
)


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
