from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    ATTR_MEDIA_CONTENT_ID,
    ATTR_MEDIA_CONTENT_TYPE,
    ATTR_MEDIA_DURATION,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_POSITION_UPDATED_AT,
    ATTR_MEDIA_SEEK_POSITION,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_FRIENDLY_NAME, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

STANDARD_SPEAKER_FEATURES = (
    MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
)

UNSEEKABLE_SPEAKER_FEATURES = (
    MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.STOP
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


@dataclass
class FakeSpeaker:
    hass: HomeAssistant
    entity_id: str
    friendly_name: str
    chromecast_late_seek: bool = False
    unseekable: bool = False
    omit_position: bool = False
    omit_position_on_stop: bool = True
    zero_position_on_stop: bool = False
    talkback: bool = False
    auto_play: bool = True
    track_duration: float = 3600.0
    state: str = MediaPlayerState.IDLE
    media_content_id: str | None = None
    media_content_type: str | None = None
    media_position: float | None = None
    media_position_updated_at: datetime | None = None
    play_media_calls: list[dict[str, Any]] = field(default_factory=list)
    seek_calls: list[float] = field(default_factory=list)
    pause_calls: int = 0
    stop_calls: int = 0
    play_calls: int = 0

    def _current_features(self) -> int:
        if self.talkback:
            return int(TALKBACK_SPEAKER_FEATURES)
        if self.unseekable:
            return int(UNSEEKABLE_SPEAKER_FEATURES)
        if self.chromecast_late_seek and self.state != MediaPlayerState.PLAYING:
            return int(UNSEEKABLE_SPEAKER_FEATURES)
        return int(STANDARD_SPEAKER_FEATURES)

    def current_extrapolated_position(self) -> float | None:
        if self.omit_position or self.media_position is None:
            return None
        if self.state == MediaPlayerState.PLAYING and self.media_position_updated_at is not None:
            elapsed = max(0.0, (dt_util.utcnow() - self.media_position_updated_at).total_seconds())
            return self.media_position + elapsed
        return self.media_position

    def write_state(self) -> None:
        attrs: dict[str, Any] = {
            ATTR_FRIENDLY_NAME: self.friendly_name,
            ATTR_SUPPORTED_FEATURES: self._current_features(),
        }
        if self.media_content_id is not None:
            attrs[ATTR_MEDIA_CONTENT_ID] = self.media_content_id
        if self.media_content_type is not None:
            attrs[ATTR_MEDIA_CONTENT_TYPE] = self.media_content_type
        if self.state in (MediaPlayerState.PLAYING, MediaPlayerState.PAUSED):
            attrs[ATTR_MEDIA_DURATION] = self.track_duration
            if not self.omit_position and self.media_position is not None:
                attrs[ATTR_MEDIA_POSITION] = self.media_position
                if self.media_position_updated_at is not None:
                    attrs[ATTR_MEDIA_POSITION_UPDATED_AT] = self.media_position_updated_at
        elif self.zero_position_on_stop and not self.omit_position:
            attrs[ATTR_MEDIA_POSITION] = 0.0
            attrs[ATTR_MEDIA_POSITION_UPDATED_AT] = dt_util.utcnow()
        elif (
            not self.omit_position_on_stop
            and not self.omit_position
            and self.media_position is not None
        ):
            attrs[ATTR_MEDIA_POSITION] = self.media_position
            if self.media_position_updated_at is not None:
                attrs[ATTR_MEDIA_POSITION_UPDATED_AT] = self.media_position_updated_at

        self.hass.states.async_set(self.entity_id, self.state, attrs)

    async def handle_play_media(self, media_content_id: str, media_content_type: str) -> None:
        resolved_id = media_content_id
        resolved_type = media_content_type
        if media_source.is_media_source_id(media_content_id):
            play_media = await media_source.async_resolve_media(
                self.hass, media_content_id, self.entity_id
            )
            resolved_id = play_media.url
            resolved_type = play_media.mime_type

        self.play_media_calls.append(
            {
                "media_content_id": resolved_id,
                "media_content_type": resolved_type,
                "original_media_content_id": media_content_id,
            }
        )
        self.media_content_id = resolved_id
        self.media_content_type = resolved_type
        self.media_position = None if self.omit_position else 0.0
        self.media_position_updated_at = None if self.omit_position else dt_util.utcnow()
        if self.auto_play:
            self.state = MediaPlayerState.PLAYING
        else:
            self.state = MediaPlayerState.BUFFERING
        self.write_state()

    def finish_buffering(self) -> None:
        self.state = MediaPlayerState.PLAYING
        if not self.omit_position:
            self.media_position = 0.0 if self.media_position is None else self.media_position
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def handle_seek(self, position: float) -> None:
        self.seek_calls.append(position)
        if not self.omit_position:
            self.media_position = position
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def handle_pause(self) -> None:
        self.pause_calls += 1
        self.pause()

    def pause(self) -> None:
        pos = self.current_extrapolated_position()
        self.state = MediaPlayerState.PAUSED
        if not self.omit_position:
            self.media_position = pos
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def handle_play(self) -> None:
        self.play_calls += 1
        self.direct_unpause()

    def direct_unpause(self) -> None:
        self.state = MediaPlayerState.PLAYING
        if not self.omit_position:
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def handle_stop(self) -> None:
        self.stop_calls += 1
        self.stop()

    def stop(self, *, target_state: str = MediaPlayerState.IDLE) -> None:
        self.state = target_state
        if self.omit_position_on_stop:
            self.media_position = None
            self.media_position_updated_at = None
        self.write_state()

    def timeout_to_idle(self) -> None:
        self.stop(target_state=MediaPlayerState.IDLE)

    def finish_track(self) -> None:
        self.stop(target_state=MediaPlayerState.IDLE)

    def take_over(
        self,
        media_content_id: str,
        *,
        media_content_type: str = "music",
        state: str = MediaPlayerState.PLAYING,
        media_position: float | None = 0.0,
    ) -> None:
        self.media_content_id = media_content_id
        self.media_content_type = media_content_type
        self.state = state
        if self.omit_position or media_position is None:
            self.media_position = None
            self.media_position_updated_at = None
        else:
            self.media_position = media_position
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()


class FakeSpeakerHub:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.speakers: dict[str, FakeSpeaker] = {}
        self._registered = False

    def _ensure_services(self) -> None:
        if self._registered:
            return
        self._registered = True

        def _targets(call: ServiceCall) -> list[FakeSpeaker]:
            raw = call.data.get(ATTR_ENTITY_ID)
            entity_ids = [raw] if isinstance(raw, str) else list(raw or [])
            return [self.speakers[eid] for eid in entity_ids if eid in self.speakers]

        async def async_play_media(call: ServiceCall) -> None:
            media_id = str(call.data[ATTR_MEDIA_CONTENT_ID])
            media_type = str(call.data.get(ATTR_MEDIA_CONTENT_TYPE, "audio/mpeg"))
            for speaker in _targets(call):
                await speaker.handle_play_media(media_id, media_type)

        async def async_media_seek(call: ServiceCall) -> None:
            position = float(call.data[ATTR_MEDIA_SEEK_POSITION])
            for speaker in _targets(call):
                speaker.handle_seek(position)

        async def async_media_pause(call: ServiceCall) -> None:
            for speaker in _targets(call):
                speaker.handle_pause()

        async def async_media_play(call: ServiceCall) -> None:
            for speaker in _targets(call):
                speaker.handle_play()

        async def async_media_stop(call: ServiceCall) -> None:
            for speaker in _targets(call):
                speaker.handle_stop()

        self.hass.services.async_register("media_player", "play_media", async_play_media)
        self.hass.services.async_register("media_player", "media_seek", async_media_seek)
        self.hass.services.async_register("media_player", "media_pause", async_media_pause)
        self.hass.services.async_register("media_player", "media_play", async_media_play)
        self.hass.services.async_register("media_player", "media_stop", async_media_stop)

    def add_speaker(
        self,
        entity_id: str,
        *,
        friendly_name: str,
        chromecast_late_seek: bool = False,
        unseekable: bool = False,
        omit_position: bool = False,
        omit_position_on_stop: bool = True,
        zero_position_on_stop: bool = False,
        talkback: bool = False,
        auto_play: bool = True,
        track_duration: float = 3600.0,
    ) -> FakeSpeaker:
        self._ensure_services()
        speaker = FakeSpeaker(
            hass=self.hass,
            entity_id=entity_id,
            friendly_name=friendly_name,
            chromecast_late_seek=chromecast_late_seek,
            unseekable=unseekable,
            omit_position=omit_position,
            omit_position_on_stop=omit_position_on_stop,
            zero_position_on_stop=zero_position_on_stop,
            talkback=talkback,
            auto_play=auto_play,
            track_duration=track_duration,
        )
        self.speakers[entity_id] = speaker
        speaker.write_state()
        return speaker
