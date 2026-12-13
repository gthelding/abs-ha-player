from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.media_player import (
    ATTR_MEDIA_CONTENT_ID,
    ATTR_MEDIA_CONTENT_TYPE,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_POSITION_UPDATED_AT,
    ATTR_MEDIA_SEEK_POSITION,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.components.media_source.models import PlayMedia
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from .api import AbsApiClient, AbsAuthError, AbsClientError, AbsNotFoundError
from .const import (
    AGREEMENT_TOLERANCE_SECONDS,
    DATA_COORDINATOR,
    DOMAIN,
    SEEK_THRESHOLD_SECONDS,
    SYNC_INTERVAL_SECONDS,
)
from .models import AbsAudioTrack, AbsChapter, AbsConfigEntry
from .speakers import SpeakerValidationError, validate_speaker

_LOGGER = logging.getLogger(__name__)
STOPPED_STATES = frozenset(
    {
        MediaPlayerState.IDLE,
        MediaPlayerState.OFF,
        MediaPlayerState.STANDBY,
    }
)


class PlaybackError(Exception):
    pass


def select_track_for_position(
    audio_tracks: tuple[AbsAudioTrack, ...],
    position: float,
) -> tuple[AbsAudioTrack, float]:
    clamped = max(0.0, position)
    for track in audio_tracks:
        track_end = track.start_offset + track.duration
        if clamped < track_end:
            return track, max(0.0, clamped - track.start_offset)
    last_track = audio_tracks[-1]
    intra_offset = max(0.0, min(clamped - last_track.start_offset, last_track.duration))
    return last_track, intra_offset


def _parse_updated_at(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return dt_util.as_utc(value)
    if isinstance(value, str):
        parsed = dt_util.parse_datetime(value)
        if parsed is not None:
            return dt_util.as_utc(parsed)
    return None


def extract_whole_position(
    state: State | None,
    track: AbsAudioTrack,
    duration: float,
    *,
    now: datetime,
    extrapolate: bool,
) -> float | None:
    if state is None:
        return None
    raw_pos = state.attributes.get(ATTR_MEDIA_POSITION)
    if raw_pos is None:
        return None
    track_pos = max(0.0, float(raw_pos))
    if extrapolate and state.state == MediaPlayerState.PLAYING:
        updated_at = _parse_updated_at(state.attributes.get(ATTR_MEDIA_POSITION_UPDATED_AT))
        if updated_at is not None:
            elapsed = max(0.0, (dt_util.as_utc(now) - updated_at).total_seconds())
            track_pos += elapsed
    if track.duration > 0:
        track_pos = min(track_pos, track.duration)
    whole = track.start_offset + track_pos
    if duration > 0:
        whole = min(whole, duration)
    return max(0.0, whole)


def speaker_supports_seek(state: State | None) -> bool:
    if state is None:
        return False
    features = int(state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) or 0)
    return bool(features & int(MediaPlayerEntityFeature.SEEK))


@dataclass(slots=True)
class ActivePlaybackSession:
    entry_id: str
    speaker_entity_id: str
    client: AbsApiClient
    session_id: str
    library_item_id: str
    episode_id: str | None
    media_type: str
    display_title: str
    display_author: str
    duration: float
    audio_tracks: tuple[AbsAudioTrack, ...]
    chapters: tuple[AbsChapter, ...]
    current_track: AbsAudioTrack
    stream_url: str
    pending_seek_offset: float | None = None
    read_only: bool = False
    sync_suppressed: bool = False
    has_started_playing: bool = False
    has_observed_position: bool = False
    last_valid_local_position: float | None = None
    last_sync_at: datetime | None = None
    is_paused: bool = False
    reloading_track: bool = False
    unsub_state: CALLBACK_TYPE | None = None
    unsub_timer: CALLBACK_TYPE | None = None
    extra_callbacks: list[Callable[[], Any]] = field(default_factory=list)

    def cancel_timers_and_listeners(self) -> None:
        if self.unsub_timer is not None:
            self.unsub_timer()
            self.unsub_timer = None
        if self.unsub_state is not None:
            self.unsub_state()
            self.unsub_state = None


class PlaybackCoordinator:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._sessions_by_speaker: dict[str, ActivePlaybackSession] = {}

    def get_session_for_speaker(self, speaker_entity_id: str) -> ActivePlaybackSession | None:
        return self._sessions_by_speaker.get(speaker_entity_id)

    def get_session_for_entry(self, entry_id: str) -> ActivePlaybackSession | None:
        for session in self._sessions_by_speaker.values():
            if session.entry_id == entry_id:
                return session
        return None

    async def async_prepare_session(
        self,
        entry: AbsConfigEntry,
        speaker_entity_id: str | None,
        item_id: str,
        *,
        episode_id: str | None = None,
        chapter_index: int | None = None,
    ) -> tuple[ActivePlaybackSession, PlayMedia]:
        try:
            validate_speaker(self.hass, speaker_entity_id)
        except SpeakerValidationError as err:
            raise PlaybackError(str(err)) from err

        assert speaker_entity_id is not None

        if chapter_index is not None and chapter_index < 0:
            raise PlaybackError(f"Invalid chapter index: {chapter_index}")

        client = entry.runtime_data.client
        existing = self._sessions_by_speaker.get(speaker_entity_id)
        if existing is not None:
            same_item = (
                existing.entry_id == entry.entry_id
                and existing.library_item_id == item_id
                and existing.episode_id == episode_id
            )
            await self.async_close_session(
                speaker_entity_id,
                write_progress=not same_item,
            )

        try:
            remote_progress = await client.async_get_progress(item_id, episode_id)
            session_data = await client.async_start_playback_session(
                item_id,
                episode_id=episode_id,
                device_id=f"abs-ha-player-{entry.entry_id}-{speaker_entity_id}",
            )
        except AbsClientError as err:
            raise PlaybackError(str(err)) from err

        if chapter_index is not None:
            if chapter_index >= len(session_data.chapters):
                await self._async_close_empty(client, session_data.session_id)
                raise PlaybackError(f"Chapter index {chapter_index} out of range for {item_id}")
            target_position = session_data.chapters[chapter_index].start
        elif remote_progress is not None and remote_progress.is_finished:
            target_position = 0.0
        elif remote_progress is not None:
            target_position = remote_progress.current_time
        else:
            target_position = 0.0

        track, intra_offset = select_track_for_position(session_data.audio_tracks, target_position)
        stream_url = client.stream_url(session_data.session_id, track.index)
        needs_seek = intra_offset > SEEK_THRESHOLD_SECONDS

        active = ActivePlaybackSession(
            entry_id=entry.entry_id,
            speaker_entity_id=speaker_entity_id,
            client=client,
            session_id=session_data.session_id,
            library_item_id=session_data.library_item_id,
            episode_id=session_data.episode_id,
            media_type=session_data.media_type,
            display_title=session_data.display_title,
            display_author=session_data.display_author,
            duration=session_data.duration,
            audio_tracks=session_data.audio_tracks,
            chapters=session_data.chapters,
            current_track=track,
            stream_url=stream_url,
            pending_seek_offset=intra_offset if needs_seek else None,
            sync_suppressed=needs_seek,
        )
        self._sessions_by_speaker[speaker_entity_id] = active
        self._attach_state_listener(active)
        return active, PlayMedia(url=stream_url, mime_type=track.mime_type)

    def _attach_state_listener(self, session: ActivePlaybackSession) -> None:
        @callback
        def _handle_state_event(event: Event[EventStateChangedData]) -> None:
            self._on_speaker_state_change(
                session,
                event.data.get("old_state"),
                event.data.get("new_state"),
            )

        session.unsub_state = async_track_state_change_event(
            self.hass,
            [session.speaker_entity_id],
            _handle_state_event,
        )

    def get_extrapolated_position(
        self,
        speaker_entity_id: str,
        *,
        now: datetime | None = None,
    ) -> float | None:
        session = self._sessions_by_speaker.get(speaker_entity_id)
        if session is None:
            return None
        current_time = now or dt_util.utcnow()
        state = self.hass.states.get(speaker_entity_id)
        pos = extract_whole_position(
            state,
            session.current_track,
            session.duration,
            now=current_time,
            extrapolate=True,
        )
        if pos is not None:
            return pos
        return session.last_valid_local_position

    def _start_sync_timer(self, session: ActivePlaybackSession) -> None:
        if session.unsub_timer is not None or session.read_only:
            return

        @callback
        def _on_tick(now: datetime) -> None:
            self.hass.async_create_task(self._async_on_sync_tick(session, now))

        session.unsub_timer = async_track_time_interval(
            self.hass,
            _on_tick,
            timedelta(seconds=SYNC_INTERVAL_SECONDS),
            cancel_on_shutdown=True,
        )

    @staticmethod
    def _stop_sync_timer(session: ActivePlaybackSession) -> None:
        if session.unsub_timer is not None:
            session.unsub_timer()
            session.unsub_timer = None

    def _enter_read_only(self, session: ActivePlaybackSession, reason: str) -> None:
        if not session.read_only:
            _LOGGER.warning(
                "Entering Read-Only Playback on %s for %s: %s",
                session.speaker_entity_id,
                session.library_item_id,
                reason,
            )
        session.read_only = True
        session.pending_seek_offset = None
        session.sync_suppressed = False
        self._stop_sync_timer(session)

    async def _async_sync_with_fallback(
        self,
        session: ActivePlaybackSession,
        *,
        current_time: float,
        time_listened: float,
    ) -> None:
        try:
            await session.client.async_sync_session(
                session.session_id,
                current_time=current_time,
                time_listened=time_listened,
                duration=session.duration,
            )
        except AbsNotFoundError:
            try:
                await session.client.async_patch_progress(
                    session.library_item_id,
                    current_time=current_time,
                    duration=session.duration,
                    is_finished=False,
                    episode_id=session.episode_id,
                )
            except AbsClientError as err:
                _LOGGER.warning(
                    "Failed fallback PATCH progress for %s: %s",
                    session.library_item_id,
                    err,
                )
        except AbsAuthError as err:
            _LOGGER.warning("ABS authentication failed during sync: %s", err)
            entry = self.hass.config_entries.async_get_entry(session.entry_id)
            if entry is not None:
                entry.async_start_reauth(self.hass)
        except AbsClientError as err:
            _LOGGER.warning("Failed to sync ABS session %s: %s", session.session_id, err)

    async def _async_on_sync_tick(
        self,
        session: ActivePlaybackSession,
        now: datetime,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        if session.read_only or session.sync_suppressed or session.pending_seek_offset is not None:
            return

        state = self.hass.states.get(session.speaker_entity_id)
        if state is None or state.state != MediaPlayerState.PLAYING:
            return

        pos = extract_whole_position(
            state,
            session.current_track,
            session.duration,
            now=now,
            extrapolate=True,
        )
        if pos is None:
            if not session.has_observed_position:
                self._enter_read_only(session, "speaker never reported media_position")
            return

        session.has_observed_position = True
        session.last_valid_local_position = pos
        time_listened = (
            max(0.0, (dt_util.as_utc(now) - dt_util.as_utc(session.last_sync_at)).total_seconds())
            if session.last_sync_at is not None
            else 0.0
        )
        session.last_sync_at = dt_util.as_utc(now)
        await self._async_sync_with_fallback(
            session,
            current_time=pos,
            time_listened=time_listened,
        )

    @callback
    def _on_speaker_state_change(
        self,
        session: ActivePlaybackSession,
        old_state: State | None,
        new_state: State | None,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        if new_state is None:
            return

        now = dt_util.utcnow()
        new_status = new_state.state

        if new_status == MediaPlayerState.PLAYING:
            if session.reloading_track:
                content_id = new_state.attributes.get(ATTR_MEDIA_CONTENT_ID)
                if content_id is not None and content_id != session.stream_url:
                    return
                session.reloading_track = False
                if session.pending_seek_offset is None:
                    session.has_started_playing = True
                    session.is_paused = False
                    session.sync_suppressed = False
                    pos = extract_whole_position(
                        new_state,
                        session.current_track,
                        session.duration,
                        now=now,
                        extrapolate=True,
                    )
                    if pos is not None:
                        session.has_observed_position = True
                        session.last_valid_local_position = pos
                    session.last_sync_at = now
                    self._start_sync_timer(session)
                    return

            if (
                old_state is not None
                and old_state.state == MediaPlayerState.PAUSED
                and session.is_paused
                and session.pending_seek_offset is None
            ):
                session.is_paused = False
                if session.read_only:
                    return
                session.sync_suppressed = True
                local_pos = extract_whole_position(
                    new_state,
                    session.current_track,
                    session.duration,
                    now=now,
                    extrapolate=False,
                )
                if local_pos is None:
                    local_pos = extract_whole_position(
                        old_state,
                        session.current_track,
                        session.duration,
                        now=now,
                        extrapolate=False,
                    )
                if local_pos is None:
                    local_pos = session.last_valid_local_position
                self.hass.async_create_task(self._async_handle_direct_unpause(session, local_pos))
                return

            if session.pending_seek_offset is not None:
                seek_offset = session.pending_seek_offset
                session.has_started_playing = True
                if not speaker_supports_seek(new_state):
                    self._enter_read_only(
                        session,
                        f"speaker does not support SEEK for offset {seek_offset:.1f}s",
                    )
                    return
                session.pending_seek_offset = None
                self.hass.async_create_task(self._async_perform_pending_seek(session, seek_offset))
                return

            session.has_started_playing = True
            session.is_paused = False
            if not session.sync_suppressed and not session.read_only:
                pos = extract_whole_position(
                    new_state,
                    session.current_track,
                    session.duration,
                    now=now,
                    extrapolate=True,
                )
                if pos is not None:
                    session.has_observed_position = True
                    session.last_valid_local_position = pos
                if session.last_sync_at is None:
                    session.last_sync_at = now
                self._start_sync_timer(session)
            return

        if new_status == MediaPlayerState.PAUSED:
            self._stop_sync_timer(session)
            session.is_paused = True
            if (
                session.read_only
                or session.sync_suppressed
                or session.pending_seek_offset is not None
            ):
                return
            pos = extract_whole_position(
                new_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=False,
            )
            if pos is None:
                pos = extract_whole_position(
                    old_state,
                    session.current_track,
                    session.duration,
                    now=now,
                    extrapolate=True,
                )
            if pos is None:
                pos = session.last_valid_local_position
            if pos is None:
                self._enter_read_only(session, "speaker never reported media_position")
                return
            session.has_observed_position = True
            session.last_valid_local_position = pos
            time_listened = (
                max(0.0, (now - dt_util.as_utc(session.last_sync_at)).total_seconds())
                if old_state is not None
                and old_state.state == MediaPlayerState.PLAYING
                and session.last_sync_at is not None
                else 0.0
            )
            session.last_sync_at = None
            self.hass.async_create_task(
                self._async_sync_with_fallback(
                    session,
                    current_time=pos,
                    time_listened=time_listened,
                )
            )
            return

        if (
            new_status in STOPPED_STATES
            and session.has_started_playing
            and not session.reloading_track
        ):
            self._stop_sync_timer(session)
            final_pos: float | None = None
            if session.pending_seek_offset is None:
                final_pos = extract_whole_position(
                    old_state,
                    session.current_track,
                    session.duration,
                    now=now,
                    extrapolate=True,
                )
                if final_pos is None:
                    final_pos = session.last_valid_local_position
            if final_pos is None and not session.read_only and not session.has_observed_position:
                self._enter_read_only(session, "speaker never reported media_position")
            time_listened = (
                max(0.0, (now - dt_util.as_utc(session.last_sync_at)).total_seconds())
                if not session.read_only
                and old_state is not None
                and old_state.state == MediaPlayerState.PLAYING
                and session.last_sync_at is not None
                else 0.0
            )
            self.hass.async_create_task(
                self.async_close_session(
                    session.speaker_entity_id,
                    write_progress=not session.read_only and final_pos is not None,
                    final_position=final_pos,
                    time_listened=time_listened,
                )
            )

    async def _async_perform_pending_seek(
        self,
        session: ActivePlaybackSession,
        seek_offset: float,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        try:
            await self.hass.services.async_call(
                "media_player",
                "media_seek",
                {
                    ATTR_ENTITY_ID: session.speaker_entity_id,
                    ATTR_MEDIA_SEEK_POSITION: seek_offset,
                },
                blocking=True,
            )
        except HomeAssistantError as err:
            self._enter_read_only(session, f"media_seek failed: {err}")
            return

        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return

        now = dt_util.utcnow()
        current_state = self.hass.states.get(session.speaker_entity_id)
        pos = extract_whole_position(
            current_state,
            session.current_track,
            session.duration,
            now=now,
            extrapolate=True,
        )
        if pos is not None:
            session.has_observed_position = True
            session.last_valid_local_position = pos
        session.sync_suppressed = False
        session.last_sync_at = now
        self._start_sync_timer(session)

    async def _async_handle_direct_unpause(
        self,
        session: ActivePlaybackSession,
        local_position: float | None,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        try:
            remote_progress = await session.client.async_get_progress(
                session.library_item_id,
                session.episode_id,
            )
        except AbsAuthError as err:
            _LOGGER.warning("ABS authentication failed during unpause check: %s", err)
            entry = self.hass.config_entries.async_get_entry(session.entry_id)
            if entry is not None:
                entry.async_start_reauth(self.hass)
            return
        except AbsClientError as err:
            _LOGGER.warning("Failed to fetch Remote Position on unpause: %s", err)
            return

        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return

        if remote_progress is None or remote_progress.is_finished:
            remote_position = 0.0
        else:
            remote_position = remote_progress.current_time

        if (
            local_position is not None
            and abs(local_position - remote_position) <= AGREEMENT_TOLERANCE_SECONDS
        ):
            session.has_observed_position = True
            session.last_valid_local_position = local_position
            session.sync_suppressed = False
            session.last_sync_at = dt_util.utcnow()
            self._start_sync_timer(session)
            return

        await self.async_reconcile_to_position(session, remote_position)

    async def async_reconcile_to_position(
        self,
        session: ActivePlaybackSession,
        target_position: float,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        target_track, intra_offset = select_track_for_position(
            session.audio_tracks, target_position
        )
        if target_track.index == session.current_track.index:
            current_state = self.hass.states.get(session.speaker_entity_id)
            if not speaker_supports_seek(current_state):
                self._enter_read_only(
                    session,
                    f"speaker does not support SEEK to reconcile position {target_position:.1f}s",
                )
                return
            await self._async_perform_pending_seek(session, intra_offset)
            return

        new_url = session.client.stream_url(session.session_id, target_track.index)
        needs_seek = intra_offset > SEEK_THRESHOLD_SECONDS
        session.current_track = target_track
        session.stream_url = new_url
        session.pending_seek_offset = intra_offset if needs_seek else None
        session.reloading_track = True
        session.sync_suppressed = True
        try:
            await self.hass.services.async_call(
                "media_player",
                "play_media",
                {
                    ATTR_ENTITY_ID: session.speaker_entity_id,
                    ATTR_MEDIA_CONTENT_ID: new_url,
                    ATTR_MEDIA_CONTENT_TYPE: target_track.mime_type,
                },
                blocking=True,
            )
        except HomeAssistantError as err:
            self._enter_read_only(session, f"play_media track reload failed: {err}")
            return

        if (
            self._sessions_by_speaker.get(session.speaker_entity_id) is session
            and session.reloading_track
        ):
            current_state = self.hass.states.get(session.speaker_entity_id)
            if current_state is not None and current_state.state == MediaPlayerState.PLAYING:
                session.reloading_track = False
                if session.pending_seek_offset is not None:
                    seek_offset = session.pending_seek_offset
                    session.pending_seek_offset = None
                    if not speaker_supports_seek(current_state):
                        self._enter_read_only(
                            session,
                            f"speaker does not support SEEK for offset {seek_offset:.1f}s",
                        )
                        return
                    await self._async_perform_pending_seek(session, seek_offset)
                else:
                    session.sync_suppressed = False
                    session.last_sync_at = dt_util.utcnow()
                    self._start_sync_timer(session)

    async def _async_close_empty(self, client: AbsApiClient, session_id: str) -> None:
        try:
            await client.async_close_session(session_id)
        except AbsNotFoundError:
            return
        except AbsClientError as err:
            _LOGGER.warning("Failed to close ABS session %s: %s", session_id, err)

    async def async_close_session(
        self,
        speaker_entity_id: str,
        *,
        write_progress: bool = True,
        final_position: float | None = None,
        time_listened: float = 0.0,
    ) -> None:
        session = self._sessions_by_speaker.pop(speaker_entity_id, None)
        if session is None:
            return
        session.cancel_timers_and_listeners()
        pos = final_position if final_position is not None else session.last_valid_local_position
        if not write_progress or session.read_only or pos is None:
            await self._async_close_empty(session.client, session.session_id)
            return
        try:
            await session.client.async_close_session(
                session.session_id,
                current_time=pos,
                time_listened=time_listened,
                duration=session.duration,
            )
        except AbsNotFoundError:
            try:
                await session.client.async_patch_progress(
                    session.library_item_id,
                    current_time=pos,
                    duration=session.duration,
                    is_finished=False,
                    episode_id=session.episode_id,
                )
            except AbsClientError as err:
                _LOGGER.warning(
                    "Failed fallback PATCH progress for %s: %s", session.library_item_id, err
                )
        except AbsClientError as err:
            _LOGGER.warning("Failed to close ABS session %s: %s", session.session_id, err)

    async def async_close_entry_sessions(self, entry_id: str) -> None:
        speaker_ids = [
            speaker_id
            for speaker_id, session in self._sessions_by_speaker.items()
            if session.entry_id == entry_id
        ]
        for speaker_id in speaker_ids:
            await self.async_close_session(speaker_id, write_progress=True)


def get_playback_coordinator(hass: HomeAssistant) -> PlaybackCoordinator:
    domain_data = hass.data.setdefault(DOMAIN, {})
    coordinator = domain_data.get(DATA_COORDINATOR)
    if coordinator is None:
        coordinator = PlaybackCoordinator(hass)
        domain_data[DATA_COORDINATOR] = coordinator
    return coordinator
