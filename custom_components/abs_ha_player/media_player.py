from __future__ import annotations

from typing import Any

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    ATTR_MEDIA_VOLUME_LEVEL,
    ATTR_MEDIA_VOLUME_MUTED,
    BrowseError,
    BrowseMedia,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_SUPPORTED_FEATURES,
    SERVICE_VOLUME_DOWN,
    SERVICE_VOLUME_MUTE,
    SERVICE_VOLUME_SET,
    SERVICE_VOLUME_UP,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .api import AbsAuthError, AbsClientError
from .identifiers import (
    build_media_source_id,
    is_root_media_source_id,
    parse_identifier,
    strip_media_source_prefix,
)
from .media_source import AbsMediaSource
from .models import AbsChapter, AbsConfigEntry, AbsLibraryItem
from .playback import ActivePlaybackSession, PlaybackError, build_play_media_service_data

CORE_BOUND_PLAYER_FEATURES = (
    MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
)
VOLUME_PASSTHROUGH_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.VOLUME_STEP
)
CHAPTER_FALLBACK_SKIP_SECONDS = 30.0


def bound_player_unique_id(entry_id: str, speaker_entity_id: str) -> str:
    return f"{entry_id}_{speaker_entity_id}"


def _ordered_chapters(chapters: tuple[AbsChapter, ...]) -> list[AbsChapter]:
    return sorted(chapters, key=lambda chapter: chapter.start)


def _chapter_index_for_position(
    ordered_chapters: list[AbsChapter],
    position: float | None,
) -> int:
    if position is None:
        return 0
    matched = 0
    for idx, chapter in enumerate(ordered_chapters):
        if chapter.start <= position + 1e-6:
            matched = idx
        else:
            break
    return matched


def _chapter_for_position(
    chapters: tuple[AbsChapter, ...],
    position: float | None,
) -> AbsChapter | None:
    if not chapters:
        return None
    ordered = _ordered_chapters(chapters)
    return ordered[_chapter_index_for_position(ordered, position)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    bound_speakers = entry.runtime_data.bound_speakers
    expected_unique_ids = {
        bound_player_unique_id(entry.entry_id, speaker_id) for speaker_id in bound_speakers
    }

    registry = er.async_get(hass)
    for reg_entry in list(er.async_entries_for_config_entry(registry, entry.entry_id)):
        if (
            reg_entry.domain == Platform.MEDIA_PLAYER
            and reg_entry.unique_id not in expected_unique_ids
        ):
            registry.async_remove(reg_entry.entity_id)

    entities = [AbsBoundPlayerEntity(hass, entry, speaker_id) for speaker_id in bound_speakers]
    if entities:
        async_add_entities(entities)


class AbsBoundPlayerEntity(MediaPlayerEntity):
    _attr_should_poll = False
    _attr_media_image_remotely_accessible = False

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AbsConfigEntry,
        speaker_entity_id: str,
    ) -> None:
        self.hass = hass
        self._entry = entry
        self._speaker_entity_id = speaker_entity_id
        self._coordinator = entry.runtime_data.coordinator
        self._attr_unique_id = bound_player_unique_id(entry.entry_id, speaker_entity_id)
        speaker_state = hass.states.get(speaker_entity_id)
        speaker_name = (
            str(speaker_state.attributes.get(ATTR_FRIENDLY_NAME) or speaker_entity_id)
            if speaker_state is not None
            else speaker_entity_id
        )
        self._attr_name = f"{speaker_name} (ABS - {entry.runtime_data.username})"
        self._attr_available = (
            speaker_state is not None and speaker_state.state != STATE_UNAVAILABLE
        )
        self._attr_state = MediaPlayerState.IDLE
        self._attr_supported_features = CORE_BOUND_PLAYER_FEATURES
        self._idle_preview: AbsLibraryItem | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._coordinator.register_session_listener(
                self._speaker_entity_id, self._handle_session_update
            )
        )
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._speaker_entity_id],
                self._handle_speaker_state_change,
            )
        )
        self._sync_attributes()
        self.async_write_ha_state()
        self.hass.async_create_task(self._async_refresh_idle_preview())

    async def _async_refresh_idle_preview(self) -> None:
        client = self._entry.runtime_data.client
        try:
            items = await client.async_get_items_in_progress(
                enabled_library_ids=self._entry.runtime_data.enabled_library_ids
            )
        except AbsAuthError:
            self._entry.async_start_reauth(self.hass)
            return
        except AbsClientError:
            return
        self._idle_preview = items[0] if items else None
        if self._get_active_session() is None and self.hass is not None:
            self._sync_attributes()
            self.async_write_ha_state()

    def _get_active_session(self) -> ActivePlaybackSession | None:
        session = self._coordinator.get_session_for_speaker(self._speaker_entity_id)
        if session is None or session.entry_id != self._entry.entry_id:
            return None
        return session

    @callback
    def _handle_session_update(self, session: ActivePlaybackSession | None) -> None:
        self._sync_attributes()
        self.async_write_ha_state()
        if session is None and self.hass is not None:
            self.hass.async_create_task(self._async_refresh_idle_preview())

    @callback
    def _handle_speaker_state_change(self, event: Event[EventStateChangedData]) -> None:
        self._sync_attributes(speaker_state=event.data.get("new_state"))
        self.async_write_ha_state()

    def _sync_attributes(self, *, speaker_state: State | None = None) -> None:
        state = (
            speaker_state
            if speaker_state is not None
            else self.hass.states.get(self._speaker_entity_id)
        )
        self._attr_available = state is not None and state.state != STATE_UNAVAILABLE
        self._sync_volume_and_features(state)

        session = self._get_active_session()
        if session is None:
            self._attr_state = MediaPlayerState.IDLE
            self._attr_media_position = None
            self._attr_media_position_updated_at = None
            preview = self._idle_preview
            if preview is None:
                self._attr_media_content_id = None
                self._attr_media_content_type = None
                self._attr_media_title = None
                self._attr_media_artist = None
                self._attr_media_album_name = None
                self._attr_media_series_title = None
                self._attr_media_episode = None
                self._attr_media_duration = None
                self._attr_media_image_url = None
                return
            self._attr_media_image_url = self._entry.runtime_data.client.cover_url(preview.item_id)
            if preview.media_type == "podcast" and preview.recent_episode is not None:
                episode = preview.recent_episode
                self._attr_media_content_id = build_media_source_id(
                    "episode",
                    self._entry.entry_id,
                    preview.item_id,
                    episode.episode_id,
                )
                self._attr_media_content_type = MediaType.EPISODE
                self._attr_media_title = episode.title or None
                self._attr_media_artist = preview.title or None
                self._attr_media_series_title = preview.title or None
                self._attr_media_episode = episode.title or None
                self._attr_media_album_name = preview.title or None
                self._attr_media_duration = episode.duration if episode.duration > 0 else None
            else:
                self._attr_media_content_id = build_media_source_id(
                    "item", self._entry.entry_id, preview.item_id
                )
                self._attr_media_content_type = MediaType.ALBUM
                self._attr_media_title = preview.title or None
                self._attr_media_artist = preview.author_name or None
                self._attr_media_album_name = None
                self._attr_media_series_title = None
                self._attr_media_episode = None
                self._attr_media_duration = preview.duration if preview.duration > 0 else None
            return

        if state is not None and state.state == MediaPlayerState.PLAYING:
            self._attr_state = MediaPlayerState.PLAYING
        elif (state is not None and state.state == MediaPlayerState.PAUSED) or session.is_paused:
            self._attr_state = MediaPlayerState.PAUSED
        elif state is not None and state.state == MediaPlayerState.BUFFERING:
            self._attr_state = MediaPlayerState.BUFFERING
        elif session.reloading_track or session.seeking_in_flight:
            self._attr_state = MediaPlayerState.PLAYING
        else:
            self._attr_state = MediaPlayerState.IDLE

        now = dt_util.utcnow()
        position = self._coordinator.get_extrapolated_position(self._speaker_entity_id, now=now)
        if position is None and session.pending_seek_offset is not None:
            position = session.current_track.start_offset + session.pending_seek_offset

        self._attr_media_duration = session.duration if session.duration > 0 else None
        self._attr_media_position = position
        self._attr_media_position_updated_at = now if position is not None else None
        self._attr_media_image_url = self._entry.runtime_data.client.cover_url(
            session.library_item_id
        )

        chapter = _chapter_for_position(session.chapters, position)
        if session.media_type == "podcast" and session.episode_id is not None:
            self._attr_media_content_id = build_media_source_id(
                "episode",
                self._entry.entry_id,
                session.library_item_id,
                session.episode_id,
            )
            self._attr_media_content_type = MediaType.EPISODE
            self._attr_media_title = session.display_title or None
            self._attr_media_artist = session.display_author or None
            self._attr_media_series_title = session.display_author or None
            self._attr_media_episode = session.display_title or None
            self._attr_media_album_name = (
                chapter.title if chapter is not None else (session.display_author or None)
            )
        else:
            self._attr_media_content_id = build_media_source_id(
                "item", self._entry.entry_id, session.library_item_id
            )
            self._attr_media_content_type = MediaType.ALBUM
            self._attr_media_title = session.display_title or None
            self._attr_media_artist = session.display_author or None
            self._attr_media_album_name = chapter.title if chapter is not None else None
            self._attr_media_series_title = None
            self._attr_media_episode = None

    def _validate_listener_media_source_id(self, media_content_id: str) -> str:
        identifier = strip_media_source_prefix(media_content_id)
        if identifier is None:
            raise BrowseError(f"Unsupported media source for Bound Player: {media_content_id}")
        parsed = parse_identifier(identifier)
        if parsed is None or parsed[1] != self._entry.entry_id:
            raise BrowseError(
                f"Playable Item does not belong to Listener {self._entry.title}: {media_content_id}"
            )
        return identifier

    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        if is_root_media_source_id(media_content_id):
            return await AbsMediaSource(self.hass).async_browse_listener_root(self._entry)

        assert media_content_id is not None
        self._validate_listener_media_source_id(media_content_id)
        return await media_source.async_browse_media(self.hass, media_content_id)

    async def _async_dispatch_play_media(
        self,
        url: str,
        mime_type: str,
        *,
        session_id: str | None = None,
    ) -> None:
        try:
            await self.hass.services.async_call(
                "media_player",
                "play_media",
                build_play_media_service_data(
                    self.hass,
                    self._speaker_entity_id,
                    url,
                    mime_type,
                ),
                blocking=True,
            )
        except HomeAssistantError:
            await self._coordinator.async_close_session(
                self._speaker_entity_id,
                write_progress=False,
                expected_session_id=session_id,
            )
            raise

    async def async_play_media(
        self,
        media_type: MediaType | str,
        media_id: str,
        **kwargs: Any,
    ) -> None:
        if not media_source.is_media_source_id(media_id):
            raise HomeAssistantError(
                f"Bound Player only supports Audiobookshelf media sources: {media_id}"
            )
        try:
            self._validate_listener_media_source_id(media_id)
        except BrowseError as err:
            raise HomeAssistantError(str(err)) from err

        play_media = await media_source.async_resolve_media(
            self.hass, media_id, self._speaker_entity_id
        )
        session = self._get_active_session()
        await self._async_dispatch_play_media(
            play_media.url,
            play_media.mime_type,
            session_id=session.session_id if session is not None else None,
        )

    async def async_media_play(self) -> None:
        session = self._get_active_session()
        if session is not None:
            speaker_state = self.hass.states.get(self._speaker_entity_id)
            is_paused = session.is_paused or (
                speaker_state is not None and speaker_state.state == MediaPlayerState.PAUSED
            )
            if not is_paused:
                return
            try:
                await self._coordinator.async_resume_paused_session(self._speaker_entity_id)
            except PlaybackError as err:
                raise HomeAssistantError(str(err)) from err
            return

        client = self._entry.runtime_data.client
        try:
            items = await client.async_get_items_in_progress(
                enabled_library_ids=self._entry.runtime_data.enabled_library_ids
            )
        except AbsAuthError as err:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(str(err)) from err
        except AbsClientError as err:
            raise HomeAssistantError(str(err)) from err

        if not items:
            raise HomeAssistantError("No in-progress Audiobookshelf items to resume")

        playable_item = items[0]
        episode_id = (
            playable_item.recent_episode.episode_id
            if playable_item.media_type == "podcast" and playable_item.recent_episode is not None
            else None
        )
        try:
            session, play_media = await self._coordinator.async_prepare_session(
                self._entry,
                self._speaker_entity_id,
                playable_item.item_id,
                episode_id=episode_id,
            )
        except PlaybackError as err:
            raise HomeAssistantError(str(err)) from err

        await self._async_dispatch_play_media(
            play_media.url,
            play_media.mime_type,
            session_id=session.session_id,
        )

    async def async_media_pause(self) -> None:
        if self._get_active_session() is None:
            return
        self._coordinator.mark_pause_requested(self._speaker_entity_id)
        await self.hass.services.async_call(
            "media_player",
            "media_pause",
            {ATTR_ENTITY_ID: self._speaker_entity_id},
            blocking=True,
        )

    def _sync_volume_and_features(self, speaker_state: State | None) -> None:
        if speaker_state is None:
            self._attr_volume_level = None
            self._attr_is_volume_muted = None
            self._attr_supported_features = CORE_BOUND_PLAYER_FEATURES | VOLUME_PASSTHROUGH_FEATURES
            return

        raw_volume = speaker_state.attributes.get(ATTR_MEDIA_VOLUME_LEVEL)
        self._attr_volume_level = (
            float(raw_volume)
            if isinstance(raw_volume, int | float) and not isinstance(raw_volume, bool)
            else None
        )
        session = self._get_active_session()
        if session is not None and session.startup_mute_active:
            self._attr_is_volume_muted = False
        else:
            raw_muted = speaker_state.attributes.get(ATTR_MEDIA_VOLUME_MUTED)
            self._attr_is_volume_muted = bool(raw_muted) if isinstance(raw_muted, bool) else None

        speaker_features = MediaPlayerEntityFeature(
            int(speaker_state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) or 0)
        )
        features = CORE_BOUND_PLAYER_FEATURES | (speaker_features & VOLUME_PASSTHROUGH_FEATURES)
        if speaker_features & MediaPlayerEntityFeature.VOLUME_SET:
            features |= MediaPlayerEntityFeature.VOLUME_STEP
        self._attr_supported_features = features

    async def async_media_stop(self) -> None:
        if self._get_active_session() is None:
            return
        await self.hass.services.async_call(
            "media_player",
            "media_stop",
            {ATTR_ENTITY_ID: self._speaker_entity_id},
            blocking=True,
        )
        if self._get_active_session() is not None:
            await self._coordinator.async_close_session(
                self._speaker_entity_id, write_progress=True, clear_playlist=True
            )

    async def async_media_seek(self, position: float) -> None:
        if self._get_active_session() is None:
            return
        await self._coordinator.async_seek(self._speaker_entity_id, position)

    async def _async_step_chapter(self, direction: int) -> None:
        session = self._get_active_session()
        if session is None:
            return
        current_pos = self._coordinator.get_extrapolated_position(self._speaker_entity_id)
        if current_pos is None:
            current_pos = session.last_valid_local_position or 0.0

        if session.chapters:
            ordered = _ordered_chapters(session.chapters)
            current_idx = _chapter_index_for_position(ordered, current_pos)
            if direction > 0:
                if current_idx + 1 >= len(ordered):
                    return
                destination = ordered[current_idx + 1].start
            else:
                prev_idx = max(0, current_idx - 1)
                destination = ordered[prev_idx].start
        elif direction > 0:
            destination = current_pos + CHAPTER_FALLBACK_SKIP_SECONDS
            if session.duration > 0:
                destination = min(destination, session.duration)
        else:
            destination = max(0.0, current_pos - CHAPTER_FALLBACK_SKIP_SECONDS)

        await self._coordinator.async_seek(self._speaker_entity_id, destination)

    async def async_media_next_track(self) -> None:
        await self._async_step_chapter(1)

    async def async_media_previous_track(self) -> None:
        await self._async_step_chapter(-1)

    async def async_set_volume_level(self, volume: float) -> None:
        await self.hass.services.async_call(
            "media_player",
            SERVICE_VOLUME_SET,
            {
                ATTR_ENTITY_ID: self._speaker_entity_id,
                ATTR_MEDIA_VOLUME_LEVEL: volume,
            },
            blocking=True,
        )

    async def async_volume_up(self) -> None:
        await self.hass.services.async_call(
            "media_player",
            SERVICE_VOLUME_UP,
            {ATTR_ENTITY_ID: self._speaker_entity_id},
            blocking=True,
        )

    async def async_volume_down(self) -> None:
        await self.hass.services.async_call(
            "media_player",
            SERVICE_VOLUME_DOWN,
            {ATTR_ENTITY_ID: self._speaker_entity_id},
            blocking=True,
        )

    async def async_mute_volume(self, mute: bool) -> None:
        self._coordinator.clear_startup_mute(self._speaker_entity_id)
        await self.hass.services.async_call(
            "media_player",
            SERVICE_VOLUME_MUTE,
            {
                ATTR_ENTITY_ID: self._speaker_entity_id,
                ATTR_MEDIA_VOLUME_MUTED: mute,
            },
            blocking=True,
        )
