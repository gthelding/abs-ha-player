from __future__ import annotations

from homeassistant.components.media_player import MediaPlayerEntityFeature, MediaPlayerState
from homeassistant.const import ATTR_FRIENDLY_NAME, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

STANDARD_SPEAKER_FEATURES = (
    MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
)

TALKBACK_SPEAKER_FEATURES = MediaPlayerEntityFeature.PLAY_MEDIA


def register_fake_speaker(
    hass: HomeAssistant,
    entity_id: str,
    *,
    friendly_name: str,
    supported_features: int = int(STANDARD_SPEAKER_FEATURES),
    state: str = MediaPlayerState.IDLE,
    platform: str | None = None,
    config_entry_id: str | None = None,
) -> str:
    if platform is not None:
        registry = er.async_get(hass)
        object_id = entity_id.removeprefix("media_player.")
        registry.async_get_or_create(
            "media_player",
            platform,
            unique_id=f"{platform}_{object_id}",
            suggested_object_id=object_id,
            config_entry=hass.config_entries.async_get_entry(config_entry_id)
            if config_entry_id
            else None,
        )

    hass.states.async_set(
        entity_id,
        state,
        {
            ATTR_FRIENDLY_NAME: friendly_name,
            ATTR_SUPPORTED_FEATURES: int(supported_features),
        },
    )
    return entity_id
