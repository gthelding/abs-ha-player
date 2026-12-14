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
    ATTR_MEDIA_VOLUME_LEVEL,
    ATTR_MEDIA_VOLUME_MUTED,
    DATA_COMPONENT,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_FRIENDLY_NAME, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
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
    defer_play_media_state: bool = False
    content_id_prefix: str = ""
    idle_on_pause: bool = False
    ignore_seek: bool = False
    idle_during_seek: bool = False
    app_id: str | None = None
    track_duration: float = 3600.0
    state: str = MediaPlayerState.IDLE
    media_content_id: str | None = None
    media_content_type: str | None = None
    media_position: float | None = None
    media_position_updated_at: datetime | None = None
    volume_level: float | None = 0.5
    is_volume_muted: bool | None = False
    supports_volume_step: bool = True
    supports_enqueue: bool = False
    supports_clear_playlist: bool = False
    play_media_calls: list[dict[str, Any]] = field(default_factory=list)
    seek_calls: list[float] = field(default_factory=list)
    pause_calls: int = 0
    stop_calls: int = 0
    play_calls: int = 0
    clear_playlist_calls: int = 0
    volume_set_calls: list[float] = field(default_factory=list)
    volume_up_calls: int = 0
    volume_down_calls: int = 0
    volume_mute_calls: list[bool] = field(default_factory=list)
    service_log: list[tuple[str, Any, str]] = field(default_factory=list)
    _pending_play: tuple[str, str] | None = field(default=None, repr=False)
    _entity: FakeSpeakerEntity | None = field(default=None, repr=False)

    def _current_features(self) -> int:
        if self.talkback:
            return int(TALKBACK_SPEAKER_FEATURES)
        if self.unseekable or (
            self.chromecast_late_seek and self.state != MediaPlayerState.PLAYING
        ):
            base = int(UNSEEKABLE_SPEAKER_FEATURES)
        else:
            base = int(STANDARD_SPEAKER_FEATURES)
        if self.supports_volume_step:
            base |= int(MediaPlayerEntityFeature.VOLUME_STEP)
        if self.supports_enqueue:
            base |= int(MediaPlayerEntityFeature.MEDIA_ENQUEUE)
        if self.supports_clear_playlist:
            base |= int(MediaPlayerEntityFeature.CLEAR_PLAYLIST)
        return base

    def current_extrapolated_position(self) -> float | None:
        if self.omit_position or self.media_position is None:
            return None
        if self.state == MediaPlayerState.PLAYING and self.media_position_updated_at is not None:
            elapsed = max(0.0, (dt_util.utcnow() - self.media_position_updated_at).total_seconds())
            return self.media_position + elapsed
        return self.media_position

    def write_state(self) -> None:
        if self._entity is not None:
            self._entity.sync_from_speaker()
            return
        attrs: dict[str, Any] = {
            ATTR_FRIENDLY_NAME: self.friendly_name,
            ATTR_SUPPORTED_FEATURES: self._current_features(),
        }
        if self.volume_level is not None:
            attrs[ATTR_MEDIA_VOLUME_LEVEL] = self.volume_level
        if self.is_volume_muted is not None:
            attrs[ATTR_MEDIA_VOLUME_MUTED] = self.is_volume_muted
        if self.media_content_id is not None:
            attrs[ATTR_MEDIA_CONTENT_ID] = self.media_content_id
        if self.media_content_type is not None:
            attrs[ATTR_MEDIA_CONTENT_TYPE] = self.media_content_type
        if self.app_id is not None:
            attrs["app_id"] = self.app_id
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

    async def handle_play_media(
        self,
        media_content_id: str,
        media_content_type: str,
        *,
        enqueue: Any = None,
    ) -> None:
        resolved_id = media_content_id
        resolved_type = media_content_type
        if media_source.is_media_source_id(media_content_id):
            play_media = await media_source.async_resolve_media(
                self.hass, media_content_id, self.entity_id
            )
            resolved_id = play_media.url
            resolved_type = play_media.mime_type

        self.service_log.append(("play_media", resolved_id, self.state))
        call_record: dict[str, Any] = {
            "media_content_id": resolved_id,
            "media_content_type": resolved_type,
            "original_media_content_id": media_content_id,
        }
        if enqueue is not None:
            call_record["enqueue"] = enqueue
        self.play_media_calls.append(call_record)
        if self.defer_play_media_state:
            self._pending_play = (resolved_id, resolved_type)
            return
        self.media_content_id = f"{self.content_id_prefix}{resolved_id}"
        self.media_content_type = resolved_type
        self.media_position = None if self.omit_position else 0.0
        self.media_position_updated_at = None if self.omit_position else dt_util.utcnow()
        if self.auto_play:
            self.state = MediaPlayerState.PLAYING
        else:
            self.state = MediaPlayerState.BUFFERING
        self.write_state()

    def apply_pending_play(self) -> None:
        assert self._pending_play is not None
        resolved_id, resolved_type = self._pending_play
        self._pending_play = None
        self.media_content_id = f"{self.content_id_prefix}{resolved_id}"
        self.media_content_type = resolved_type
        self.media_position = None if self.omit_position else 0.0
        self.media_position_updated_at = None if self.omit_position else dt_util.utcnow()
        self.state = MediaPlayerState.PLAYING
        self.write_state()

    def finish_buffering(self) -> None:
        self.state = MediaPlayerState.PLAYING
        if not self.omit_position:
            self.media_position = 0.0 if self.media_position is None else self.media_position
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def handle_seek(self, position: float) -> None:
        self.service_log.append(("media_seek", position, self.state))
        self.seek_calls.append(position)
        if self.ignore_seek:
            self.write_state()
            return
        if self.idle_during_seek:
            self.state = MediaPlayerState.IDLE
            if not self.omit_position:
                self.media_position = position
                self.media_position_updated_at = dt_util.utcnow()
            self.write_state()
            return
        if not self.omit_position:
            self.media_position = position
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def complete_seek(self, position: float) -> None:
        self.state = MediaPlayerState.PLAYING
        if not self.omit_position:
            self.media_position = position
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def handle_pause(self) -> None:
        self.service_log.append(("media_pause", None, self.state))
        self.pause_calls += 1
        if self.idle_on_pause:
            pos = self.current_extrapolated_position()
            self.state = MediaPlayerState.IDLE
            if not self.omit_position and pos is not None:
                self.media_position = pos
                self.media_position_updated_at = dt_util.utcnow()
            self.write_state()
            return
        self.pause()

    def pause(self) -> None:
        pos = self.current_extrapolated_position()
        self.state = MediaPlayerState.PAUSED
        if not self.omit_position:
            self.media_position = pos
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def handle_play(self) -> None:
        self.service_log.append(("media_play", None, self.state))
        self.play_calls += 1
        self.direct_unpause()

    def direct_unpause(self) -> None:
        self.state = MediaPlayerState.PLAYING
        if not self.omit_position:
            self.media_position_updated_at = dt_util.utcnow()
        self.write_state()

    def handle_stop(self) -> None:
        self.service_log.append(("media_stop", None, self.state))
        self.stop_calls += 1
        self.stop()

    def handle_clear_playlist(self) -> None:
        self.service_log.append(("clear_playlist", None, self.state))
        self.clear_playlist_calls += 1
        self.media_content_id = None
        self.media_content_type = None
        self.media_position = None
        self.media_position_updated_at = None
        self.write_state()

    def handle_volume_set(self, volume: float) -> None:
        self.service_log.append(("volume_set", volume, self.state))
        self.volume_set_calls.append(volume)
        self.volume_level = max(0.0, min(1.0, volume))
        self.write_state()

    def handle_volume_up(self) -> None:
        self.service_log.append(("volume_up", None, self.state))
        self.volume_up_calls += 1
        base = self.volume_level if self.volume_level is not None else 0.0
        self.volume_level = round(min(1.0, base + 0.1), 2)
        self.write_state()

    def handle_volume_down(self) -> None:
        self.service_log.append(("volume_down", None, self.state))
        self.volume_down_calls += 1
        base = self.volume_level if self.volume_level is not None else 0.0
        self.volume_level = round(max(0.0, base - 0.1), 2)
        self.write_state()

    def handle_volume_mute(self, mute: bool) -> None:
        self.service_log.append(("volume_mute", mute, self.state))
        self.volume_mute_calls.append(mute)
        self.is_volume_muted = mute
        self.write_state()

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


class FakeSpeakerEntity(MediaPlayerEntity):
    _attr_should_poll = False

    def __init__(self, speaker: FakeSpeaker) -> None:
        self._speaker = speaker
        self.entity_id = speaker.entity_id
        self._attr_name = speaker.friendly_name
        self._apply_attributes()

    def _apply_attributes(self) -> None:
        speaker = self._speaker
        self._attr_state = MediaPlayerState(speaker.state)
        self._attr_supported_features = MediaPlayerEntityFeature(speaker._current_features())
        self._attr_volume_level = speaker.volume_level
        self._attr_is_volume_muted = speaker.is_volume_muted
        self._attr_media_content_id = speaker.media_content_id
        self._attr_media_content_type = speaker.media_content_type
        self._attr_app_id = speaker.app_id
        if speaker.state in (MediaPlayerState.PLAYING, MediaPlayerState.PAUSED):
            self._attr_media_duration = speaker.track_duration
            if not speaker.omit_position and speaker.media_position is not None:
                self._attr_media_position = speaker.media_position
                self._attr_media_position_updated_at = speaker.media_position_updated_at
            else:
                self._attr_media_position = None
                self._attr_media_position_updated_at = None
        elif speaker.zero_position_on_stop and not speaker.omit_position:
            self._attr_media_duration = None
            self._attr_media_position = 0.0
            self._attr_media_position_updated_at = dt_util.utcnow()
        elif (
            not speaker.omit_position_on_stop
            and not speaker.omit_position
            and speaker.media_position is not None
        ):
            self._attr_media_duration = None
            self._attr_media_position = speaker.media_position
            self._attr_media_position_updated_at = speaker.media_position_updated_at
        else:
            self._attr_media_duration = None
            self._attr_media_position = None
            self._attr_media_position_updated_at = None

    def sync_from_speaker(self) -> None:
        self._apply_attributes()
        if self.hass is not None:
            self.async_write_ha_state()

    async def async_play_media(self, media_type: str, media_id: str, **kwargs: Any) -> None:
        await self._speaker.handle_play_media(media_id, media_type, enqueue=kwargs.get("enqueue"))

    async def async_media_seek(self, position: float) -> None:
        self._speaker.handle_seek(position)

    async def async_media_pause(self) -> None:
        self._speaker.handle_pause()

    async def async_media_play(self) -> None:
        self._speaker.handle_play()

    async def async_media_stop(self) -> None:
        self._speaker.handle_stop()

    async def async_clear_playlist(self) -> None:
        self._speaker.handle_clear_playlist()

    async def async_set_volume_level(self, volume: float) -> None:
        self._speaker.handle_volume_set(volume)

    async def async_volume_up(self) -> None:
        self._speaker.handle_volume_up()

    async def async_volume_down(self) -> None:
        self._speaker.handle_volume_down()

    async def async_mute_volume(self, mute: bool) -> None:
        self._speaker.handle_volume_mute(mute)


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
            enqueue = call.data.get("enqueue")
            for speaker in _targets(call):
                await speaker.handle_play_media(media_id, media_type, enqueue=enqueue)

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

        async def async_clear_playlist(call: ServiceCall) -> None:
            for speaker in _targets(call):
                speaker.handle_clear_playlist()

        async def async_volume_mute(call: ServiceCall) -> None:
            mute = bool(call.data[ATTR_MEDIA_VOLUME_MUTED])
            for speaker in _targets(call):
                speaker.handle_volume_mute(mute)

        self.hass.services.async_register("media_player", "play_media", async_play_media)
        self.hass.services.async_register("media_player", "media_seek", async_media_seek)
        self.hass.services.async_register("media_player", "media_pause", async_media_pause)
        self.hass.services.async_register("media_player", "media_play", async_media_play)
        self.hass.services.async_register("media_player", "media_stop", async_media_stop)
        self.hass.services.async_register("media_player", "clear_playlist", async_clear_playlist)
        self.hass.services.async_register("media_player", "volume_mute", async_volume_mute)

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
        content_id_prefix: str = "",
        idle_on_pause: bool = False,
        ignore_seek: bool = False,
        idle_during_seek: bool = False,
        app_id: str | None = None,
        track_duration: float = 3600.0,
        supports_enqueue: bool = False,
        supports_clear_playlist: bool = False,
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
            content_id_prefix=content_id_prefix,
            idle_on_pause=idle_on_pause,
            ignore_seek=ignore_seek,
            idle_during_seek=idle_during_seek,
            app_id=app_id,
            track_duration=track_duration,
            supports_enqueue=supports_enqueue,
            supports_clear_playlist=supports_clear_playlist,
        )
        self.speakers[entity_id] = speaker
        speaker.write_state()
        return speaker

    async def async_add_speaker(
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
        content_id_prefix: str = "",
        idle_on_pause: bool = False,
        ignore_seek: bool = False,
        idle_during_seek: bool = False,
        app_id: str | None = None,
        track_duration: float = 3600.0,
        volume_level: float | None = 0.5,
        is_volume_muted: bool | None = False,
        supports_volume_step: bool = True,
        supports_enqueue: bool = False,
        supports_clear_playlist: bool = False,
    ) -> FakeSpeaker:
        if DATA_COMPONENT not in self.hass.data:
            assert await async_setup_component(self.hass, "media_player", {})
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
            content_id_prefix=content_id_prefix,
            idle_on_pause=idle_on_pause,
            ignore_seek=ignore_seek,
            idle_during_seek=idle_during_seek,
            app_id=app_id,
            track_duration=track_duration,
            volume_level=volume_level,
            is_volume_muted=is_volume_muted,
            supports_volume_step=supports_volume_step,
            supports_enqueue=supports_enqueue,
            supports_clear_playlist=supports_clear_playlist,
        )
        entity = FakeSpeakerEntity(speaker)
        speaker._entity = entity
        self.speakers[entity_id] = speaker
        component = self.hass.data[DATA_COMPONENT]
        await component.async_add_entities([entity])
        return speaker
