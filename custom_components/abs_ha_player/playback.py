from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.media_player import (
    ATTR_MEDIA_CONTENT_ID,
    ATTR_MEDIA_CONTENT_TYPE,
    ATTR_MEDIA_ENQUEUE,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_POSITION_UPDATED_AT,
    ATTR_MEDIA_SEEK_POSITION,
    ATTR_MEDIA_VOLUME_MUTED,
    MediaPlayerEnqueue,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.components.media_source.models import PlayMedia
from homeassistant.const import (
    ATTR_DOMAIN,
    ATTR_ENTITY_ID,
    ATTR_SERVICE,
    ATTR_SERVICE_DATA,
    ATTR_SUPPORTED_FEATURES,
    EVENT_CALL_SERVICE,
    EVENT_HOMEASSISTANT_STOP,
    SERVICE_VOLUME_MUTE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import AbsApiClient, AbsAuthError, AbsClientError, AbsNotFoundError
from .const import (
    ACTIVE_SESSIONS_STORAGE_KEY,
    ACTIVE_SESSIONS_STORAGE_VERSION,
    ADOPTION_MAX_AGE_SECONDS,
    ADOPTION_WAIT_TIMEOUT_SECONDS,
    AGREEMENT_TOLERANCE_SECONDS,
    DATA_COORDINATOR,
    DOMAIN,
    PLAYING_WAIT_TIMEOUT_SECONDS,
    SEEK_LANDING_EARLY_TOLERANCE_SECONDS,
    SEEK_LANDING_LATE_TOLERANCE_SECONDS,
    SEEK_SETTLE_TIMEOUT_SECONDS,
    SEEK_THRESHOLD_SECONDS,
    SYNC_INTERVAL_SECONDS,
    TRACK_END_TOLERANCE_SECONDS,
)
from .models import AbsAudioTrack, AbsChapter, AbsConfigEntry
from .speakers import SpeakerValidationError, validate_speaker

_LOGGER = logging.getLogger(__name__)
STOPPED_STATES = frozenset(
    {
        MediaPlayerState.IDLE,
        MediaPlayerState.OFF,
        "standby",
    }
)
ADOPTABLE_STATES = frozenset(
    {
        MediaPlayerState.PLAYING,
        MediaPlayerState.PAUSED,
        MediaPlayerState.BUFFERING,
    }
)
PENDING_SPEAKER_STATES = frozenset(
    {
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    }
)


def build_play_media_service_data(
    hass: HomeAssistant,
    speaker_entity_id: str,
    url: str,
    mime_type: str,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        ATTR_ENTITY_ID: speaker_entity_id,
        ATTR_MEDIA_CONTENT_ID: url,
        ATTR_MEDIA_CONTENT_TYPE: mime_type,
    }
    state = hass.states.get(speaker_entity_id)
    features = int(state.attributes.get(ATTR_SUPPORTED_FEATURES, 0)) if state is not None else 0
    if features & int(MediaPlayerEntityFeature.MEDIA_ENQUEUE):
        data[ATTR_MEDIA_ENQUEUE] = MediaPlayerEnqueue.REPLACE
    return data


def _position_landed(pos: float | None, target: float) -> bool:
    if pos is None:
        return False
    return (
        (target - SEEK_LANDING_EARLY_TOLERANCE_SECONDS)
        <= pos
        <= (target + SEEK_LANDING_LATE_TOLERANCE_SECONDS)
    )


def _matches_stream_url(content_id: Any, stream_url: str | None) -> bool:
    if not isinstance(content_id, str) or not content_id or not stream_url:
        return False
    if content_id == stream_url:
        return True
    idx = content_id.find(stream_url)
    if idx == -1:
        return False
    end = idx + len(stream_url)
    if end < len(content_id) and content_id[end] not in ("?", "#"):
        return False
    return idx == 0 or content_id[idx - 1] in ("/", ":")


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


def _next_track(
    audio_tracks: tuple[AbsAudioTrack, ...],
    current: AbsAudioTrack,
) -> AbsAudioTrack | None:
    for idx, track in enumerate(audio_tracks):
        if track.index == current.index:
            if idx + 1 < len(audio_tracks):
                return audio_tracks[idx + 1]
            return None
    return None


def _parse_updated_at(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return dt_util.as_utc(value)
    if isinstance(value, str):
        parsed = dt_util.parse_datetime(value)
        if parsed is not None:
            return dt_util.as_utc(parsed)
    return None


def _is_music_assistant_speaker(state: State | None) -> bool:
    if state is None:
        return False
    return (
        state.attributes.get("app_id") == "music_assistant"
        or "mass_player_type" in state.attributes
    )


def extract_whole_position(
    state: State | None,
    track: AbsAudioTrack,
    duration: float,
    *,
    now: datetime,
    extrapolate: bool,
    position_offset: float = 0.0,
) -> float | None:
    if state is None:
        return None
    raw_pos = state.attributes.get(ATTR_MEDIA_POSITION)
    if raw_pos is None:
        return None
    track_pos = max(0.0, float(raw_pos) + position_offset)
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


def speaker_supports_clear_playlist(state: State | None) -> bool:
    if state is None:
        return False
    features = int(state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) or 0)
    return bool(features & int(MediaPlayerEntityFeature.CLEAR_PLAYLIST))


def speaker_supports_volume_mute(state: State | None) -> bool:
    if state is None:
        return False
    features = int(state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) or 0)
    return bool(features & int(MediaPlayerEntityFeature.VOLUME_MUTE))


def _elapsed_time_listened(
    session: ActivePlaybackSession,
    now: datetime,
    *,
    state: State | None = None,
    require_playing: bool = False,
) -> float:
    if session.read_only or session.last_sync_at is None:
        return 0.0
    if require_playing and (state is None or state.state != MediaPlayerState.PLAYING):
        return 0.0
    return max(0.0, (dt_util.as_utc(now) - dt_util.as_utc(session.last_sync_at)).total_seconds())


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
    seeking_in_flight: bool = False
    seek_service_in_flight: bool = False
    startup_mute_active: bool = False
    internal_mute_calls_in_flight: int = 0
    awaiting_seek_target: float | None = None
    last_seek_offset: float | None = None
    last_seek_at: datetime | None = None
    seek_position_base: float = 0.0
    read_only: bool = False
    sync_suppressed: bool = False
    has_started_playing: bool = False
    has_observed_our_stream: bool = False
    has_observed_position: bool = False
    last_valid_local_position: float | None = None
    last_sync_at: datetime | None = None
    is_paused: bool = False
    pause_synced: bool = False
    explicit_pause_requested: bool = False
    speaker_idled_on_pause: bool = False
    reloading_track: bool = False
    previous_stream_url: str | None = None
    explicit_stop_requested: bool = False
    unsub_state: CALLBACK_TYPE | None = None
    unsub_timer: CALLBACK_TYPE | None = None
    unsub_playing_wait: CALLBACK_TYPE | None = None
    unsub_seek_wait: CALLBACK_TYPE | None = None

    def cancel_timers_and_listeners(self) -> None:
        if self.unsub_seek_wait is not None:
            self.unsub_seek_wait()
            self.unsub_seek_wait = None
        if self.unsub_playing_wait is not None:
            self.unsub_playing_wait()
            self.unsub_playing_wait = None
        if self.unsub_timer is not None:
            self.unsub_timer()
            self.unsub_timer = None
        if self.unsub_state is not None:
            self.unsub_state()
            self.unsub_state = None


type SessionListener = Callable[[ActivePlaybackSession | None], None]


@dataclass(slots=True)
class PersistedSessionRecord:
    entry_id: str
    speaker_entity_id: str
    library_item_id: str
    episode_id: str | None
    stream_url: str
    track_index: int
    seek_position_base: float
    last_valid_local_position: float | None
    read_only: bool
    saved_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "speaker_entity_id": self.speaker_entity_id,
            "library_item_id": self.library_item_id,
            "episode_id": self.episode_id,
            "stream_url": self.stream_url,
            "track_index": self.track_index,
            "seek_position_base": self.seek_position_base,
            "last_valid_local_position": self.last_valid_local_position,
            "read_only": self.read_only,
            "saved_at": dt_util.as_utc(self.saved_at).isoformat(),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> PersistedSessionRecord | None:
        if not isinstance(raw, dict):
            return None
        entry_id = str(raw.get("entry_id") or "")
        speaker_entity_id = str(raw.get("speaker_entity_id") or "")
        library_item_id = str(raw.get("library_item_id") or "")
        stream_url = str(raw.get("stream_url") or "")
        saved_at = _parse_updated_at(raw.get("saved_at"))
        if (
            not entry_id
            or not speaker_entity_id
            or not library_item_id
            or not stream_url
            or saved_at is None
        ):
            return None
        raw_episode = raw.get("episode_id")
        episode_id = str(raw_episode) if raw_episode else None
        raw_pos = raw.get("last_valid_local_position")
        last_pos = (
            max(0.0, float(raw_pos))
            if isinstance(raw_pos, int | float) and not isinstance(raw_pos, bool)
            else None
        )
        try:
            track_index = max(1, int(raw.get("track_index") or 1))
            seek_base = max(0.0, float(raw.get("seek_position_base") or 0.0))
        except TypeError, ValueError:
            return None
        return cls(
            entry_id=entry_id,
            speaker_entity_id=speaker_entity_id,
            library_item_id=library_item_id,
            episode_id=episode_id,
            stream_url=stream_url,
            track_index=track_index,
            seek_position_base=seek_base,
            last_valid_local_position=last_pos,
            read_only=bool(raw.get("read_only", False)),
            saved_at=saved_at,
        )


@dataclass(slots=True)
class PendingAdoption:
    record: PersistedSessionRecord
    unsub_state: CALLBACK_TYPE | None = None
    unsub_timeout: CALLBACK_TYPE | None = None

    def cancel(self) -> None:
        if self.unsub_state is not None:
            self.unsub_state()
            self.unsub_state = None
        if self.unsub_timeout is not None:
            self.unsub_timeout()
            self.unsub_timeout = None


class PlaybackCoordinator:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._sessions_by_speaker: dict[str, ActivePlaybackSession] = {}
        self._registered_entries: set[str] = set()
        self._session_listeners: dict[str, list[SessionListener]] = {}
        self._unsub_call_service: CALLBACK_TYPE | None = None
        self._unsub_stop: CALLBACK_TYPE | None = None
        self._store: Store[dict[str, Any]] = Store(
            hass,
            ACTIVE_SESSIONS_STORAGE_VERSION,
            ACTIVE_SESSIONS_STORAGE_KEY,
        )
        self._store_loaded = False
        self._store_lock = asyncio.Lock()
        self._persisted_records: dict[str, PersistedSessionRecord] = {}
        self._pending_adoptions: dict[str, PendingAdoption] = {}

    def _maybe_trigger_reauth(self, entry_id: str, err: AbsClientError) -> None:
        if isinstance(err, AbsAuthError):
            entry = self.hass.config_entries.async_get_entry(entry_id)
            if entry is not None:
                entry.async_start_reauth(self.hass)

    def register_session_listener(
        self,
        speaker_entity_id: str,
        listener: SessionListener,
    ) -> CALLBACK_TYPE:
        listeners = self._session_listeners.setdefault(speaker_entity_id, [])
        listeners.append(listener)

        @callback
        def _unsub() -> None:
            current = self._session_listeners.get(speaker_entity_id)
            if current is None:
                return
            try:
                current.remove(listener)
            except ValueError:
                return
            if not current:
                self._session_listeners.pop(speaker_entity_id, None)

        return _unsub

    def _notify_session_listeners(
        self,
        speaker_entity_id: str,
        session: ActivePlaybackSession | None,
    ) -> None:
        for listener in list(self._session_listeners.get(speaker_entity_id, ())):
            listener(session)

    def _ensure_stop_listener(self) -> None:
        if self._unsub_stop is not None:
            return

        async def _on_ha_stop(event: Event) -> None:
            self._unsub_stop = None
            await self.async_close_all_sessions()

        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP,
            _on_ha_stop,
        )

    def _cleanup_stop_listener(self) -> None:
        if self._unsub_stop is not None:
            self._unsub_stop()
            self._unsub_stop = None

    def register_entry(self, entry_id: str) -> None:
        self._registered_entries.add(entry_id)
        self._ensure_stop_listener()

    def unregister_entry(self, entry_id: str) -> None:
        self._cancel_entry_pending_adoptions(entry_id)
        self._registered_entries.discard(entry_id)
        if not self._registered_entries and not self._sessions_by_speaker:
            self._cleanup_stop_listener()
            self._maybe_cleanup_call_service_listener()

    async def _async_ensure_store_loaded(self) -> None:
        if self._store_loaded:
            return
        async with self._store_lock:
            if self._store_loaded:
                return
            try:
                raw_data = await self._store.async_load()
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Failed to load persisted ABS playback sessions: %s", err)
                raw_data = None
            if isinstance(raw_data, dict):
                raw_sessions = raw_data.get("sessions")
                if isinstance(raw_sessions, list):
                    for item in raw_sessions:
                        parsed = PersistedSessionRecord.from_dict(item)
                        if (
                            parsed is not None
                            and parsed.speaker_entity_id not in self._persisted_records
                        ):
                            self._persisted_records[parsed.speaker_entity_id] = parsed
            self._store_loaded = True

    async def _async_save_persisted_records(self) -> None:
        async with self._store_lock:
            payload = {
                "sessions": [record.to_dict() for record in self._persisted_records.values()]
            }
            try:
                await self._store.async_save(payload)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Failed to save persisted ABS playback sessions: %s", err)

    def _should_persist_for_adoption(self, session: ActivePlaybackSession) -> bool:
        if not session.has_started_playing:
            return False
        if session.is_paused and session.speaker_idled_on_pause:
            return False
        state = self.hass.states.get(session.speaker_entity_id)
        if state is None or state.state not in ADOPTABLE_STATES:
            return False
        content_id = state.attributes.get(ATTR_MEDIA_CONTENT_ID)
        if _matches_stream_url(content_id, session.stream_url):
            return True
        return bool(
            session.reloading_track and _matches_stream_url(content_id, session.previous_stream_url)
        )

    @staticmethod
    def _build_persisted_record(
        session: ActivePlaybackSession,
        position: float | None,
        now: datetime,
    ) -> PersistedSessionRecord:
        return PersistedSessionRecord(
            entry_id=session.entry_id,
            speaker_entity_id=session.speaker_entity_id,
            library_item_id=session.library_item_id,
            episode_id=session.episode_id,
            stream_url=session.stream_url,
            track_index=session.current_track.index,
            seek_position_base=session.seek_position_base,
            last_valid_local_position=(
                position if position is not None else session.last_valid_local_position
            ),
            read_only=session.read_only,
            saved_at=dt_util.as_utc(now),
        )

    def _schedule_persist_snapshot(self, session: ActivePlaybackSession) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        if not self._should_persist_for_adoption(session):
            return
        self._persisted_records[session.speaker_entity_id] = self._build_persisted_record(
            session,
            session.last_valid_local_position,
            dt_util.utcnow(),
        )
        self.hass.async_create_task(self._async_save_persisted_records())

    def _cancel_pending_adoption(
        self,
        speaker_entity_id: str,
        *,
        remove_persisted: bool = False,
    ) -> None:
        pending = self._pending_adoptions.pop(speaker_entity_id, None)
        if pending is not None:
            pending.cancel()
        if remove_persisted and speaker_entity_id in self._persisted_records:
            self._persisted_records.pop(speaker_entity_id, None)
            self.hass.async_create_task(self._async_save_persisted_records())

    def _cancel_entry_pending_adoptions(self, entry_id: str) -> None:
        matching = [
            speaker_id
            for speaker_id, pending in self._pending_adoptions.items()
            if pending.record.entry_id == entry_id
        ]
        for speaker_id in matching:
            pending = self._pending_adoptions.pop(speaker_id, None)
            if pending is not None:
                pending.cancel()

    def _cancel_all_pending_adoptions(self) -> None:
        for speaker_id in list(self._pending_adoptions):
            pending = self._pending_adoptions.pop(speaker_id, None)
            if pending is not None:
                pending.cancel()

    async def async_discard_entry_persisted_sessions(self, entry_id: str) -> None:
        await self._async_ensure_store_loaded()
        self._cancel_entry_pending_adoptions(entry_id)
        removed = False
        for speaker_id in [
            sid for sid, record in self._persisted_records.items() if record.entry_id == entry_id
        ]:
            self._persisted_records.pop(speaker_id, None)
            removed = True
        if removed:
            await self._async_save_persisted_records()

    async def async_restore_entry_sessions(self, entry: AbsConfigEntry) -> None:
        await self._async_ensure_store_loaded()
        now = dt_util.utcnow()
        records = [
            record
            for record in list(self._persisted_records.values())
            if record.entry_id == entry.entry_id
        ]
        if not records:
            return
        dirty = False
        for record in records:
            if self._sessions_by_speaker.get(record.speaker_entity_id) is not None:
                continue
            age = max(0.0, (now - dt_util.as_utc(record.saved_at)).total_seconds())
            if age > ADOPTION_MAX_AGE_SECONDS:
                self._persisted_records.pop(record.speaker_entity_id, None)
                dirty = True
                continue
            state = self.hass.states.get(record.speaker_entity_id)
            if state is None or state.state in PENDING_SPEAKER_STATES:
                self._register_pending_adoption(entry, record)
            else:
                await self._async_evaluate_adoption_state(entry, record, state)
        if dirty:
            await self._async_save_persisted_records()

    def _register_pending_adoption(
        self,
        entry: AbsConfigEntry,
        record: PersistedSessionRecord,
    ) -> None:
        self._cancel_pending_adoption(record.speaker_entity_id, remove_persisted=False)
        pending = PendingAdoption(record=record)

        @callback
        def _on_speaker_available(event: Event[EventStateChangedData]) -> None:
            new_state = event.data.get("new_state")
            if new_state is None or new_state.state in PENDING_SPEAKER_STATES:
                return
            if self._pending_adoptions.get(record.speaker_entity_id) is not pending:
                return
            self._pending_adoptions.pop(record.speaker_entity_id, None)
            pending.cancel()
            self.hass.async_create_task(
                self._async_evaluate_adoption_state(entry, record, new_state)
            )

        @callback
        def _on_adoption_timeout(_now: datetime) -> None:
            if self._pending_adoptions.get(record.speaker_entity_id) is not pending:
                return
            self._pending_adoptions.pop(record.speaker_entity_id, None)
            pending.unsub_timeout = None
            pending.cancel()
            if self._persisted_records.pop(record.speaker_entity_id, None) is not None:
                self.hass.async_create_task(self._async_save_persisted_records())

        pending.unsub_state = async_track_state_change_event(
            self.hass,
            [record.speaker_entity_id],
            _on_speaker_available,
        )
        pending.unsub_timeout = async_call_later(
            self.hass,
            ADOPTION_WAIT_TIMEOUT_SECONDS,
            _on_adoption_timeout,
        )
        self._pending_adoptions[record.speaker_entity_id] = pending

    async def _async_evaluate_adoption_state(
        self,
        entry: AbsConfigEntry,
        record: PersistedSessionRecord,
        state: State,
    ) -> None:
        if entry.entry_id not in self._registered_entries:
            return
        if self._sessions_by_speaker.get(record.speaker_entity_id) is not None:
            return
        content_id = state.attributes.get(ATTR_MEDIA_CONTENT_ID)
        if state.state not in ADOPTABLE_STATES or not _matches_stream_url(
            content_id, record.stream_url
        ):
            if self._persisted_records.pop(record.speaker_entity_id, None) is not None:
                await self._async_save_persisted_records()
            if state.state in STOPPED_STATES and _matches_stream_url(content_id, record.stream_url):
                await self._async_clear_closed_session_playlist(
                    record.speaker_entity_id, record.stream_url
                )
            return

        client = entry.runtime_data.client
        try:
            session_data = await client.async_start_playback_session(
                record.library_item_id,
                episode_id=record.episode_id,
                device_id=f"abs-ha-player-{entry.entry_id}-{record.speaker_entity_id}",
            )
        except AbsClientError as err:
            self._maybe_trigger_reauth(entry.entry_id, err)
            _LOGGER.warning(
                "Failed to re-adopt ABS stream on %s for %s: %s",
                record.speaker_entity_id,
                record.library_item_id,
                err,
            )
            return

        if (
            entry.entry_id not in self._registered_entries
            or self._sessions_by_speaker.get(record.speaker_entity_id) is not None
        ):
            await self._async_close_empty(client, entry.entry_id, session_data.session_id)
            return

        live_state = self.hass.states.get(record.speaker_entity_id)
        if (
            live_state is None
            or live_state.state not in ADOPTABLE_STATES
            or not _matches_stream_url(
                live_state.attributes.get(ATTR_MEDIA_CONTENT_ID), record.stream_url
            )
        ):
            await self._async_close_empty(client, entry.entry_id, session_data.session_id)
            if self._persisted_records.pop(record.speaker_entity_id, None) is not None:
                await self._async_save_persisted_records()
            return

        current_track = next(
            (track for track in session_data.audio_tracks if track.index == record.track_index),
            session_data.audio_tracks[0],
        )
        now = dt_util.utcnow()
        is_playing = live_state.state == MediaPlayerState.PLAYING
        is_paused = live_state.state == MediaPlayerState.PAUSED
        pos = extract_whole_position(
            live_state,
            current_track,
            session_data.duration,
            now=now,
            extrapolate=is_playing,
            position_offset=record.seek_position_base,
        )
        read_only = record.read_only
        if (
            pos is not None
            and record.last_valid_local_position is not None
            and pos + AGREEMENT_TOLERANCE_SECONDS < record.last_valid_local_position
        ):
            read_only = True
            _LOGGER.warning(
                "Entering Read-Only Playback on re-adopted %s for %s: "
                "speaker position %.1fs behind saved %.1fs",
                record.speaker_entity_id,
                record.library_item_id,
                pos,
                record.last_valid_local_position,
            )
        if pos is None:
            pos = record.last_valid_local_position

        active = ActivePlaybackSession(
            entry_id=entry.entry_id,
            speaker_entity_id=record.speaker_entity_id,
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
            current_track=current_track,
            stream_url=record.stream_url,
            last_seek_offset=(
                record.seek_position_base if record.seek_position_base > 0.0 else None
            ),
            seek_position_base=record.seek_position_base,
            read_only=read_only,
            has_started_playing=True,
            has_observed_our_stream=True,
            has_observed_position=pos is not None,
            last_valid_local_position=pos,
            last_sync_at=now if is_playing and not read_only else None,
            is_paused=is_paused,
            pause_synced=is_paused,
        )
        self._sessions_by_speaker[record.speaker_entity_id] = active
        self._ensure_stop_listener()
        self._ensure_call_service_listener()
        self._attach_state_listener(active)
        if is_playing and not active.read_only:
            self._start_sync_timer(active)
        self._persisted_records[record.speaker_entity_id] = self._build_persisted_record(
            active, pos, now
        )
        await self._async_save_persisted_records()
        self._notify_session_listeners(record.speaker_entity_id, active)

        if is_playing and not active.read_only and pos is not None:
            elapsed = max(
                0.0,
                min(
                    (now - dt_util.as_utc(record.saved_at)).total_seconds(),
                    ADOPTION_MAX_AGE_SECONDS,
                ),
            )
            await self._async_sync_with_fallback(
                active,
                current_time=pos,
                time_listened=elapsed,
            )

    def _ensure_call_service_listener(self) -> None:
        if self._unsub_call_service is not None:
            return

        @callback
        def _is_media_control_event(event_data: dict[str, Any]) -> bool:
            return event_data.get(ATTR_DOMAIN) == "media_player" and event_data.get(
                ATTR_SERVICE
            ) in ("media_stop", "turn_off", "media_pause", SERVICE_VOLUME_MUTE)

        @callback
        def _on_call_service(event: Event) -> None:
            service = event.data.get(ATTR_SERVICE)
            service_data = event.data.get(ATTR_SERVICE_DATA)
            if not isinstance(service_data, dict):
                return
            raw_ids = service_data.get(ATTR_ENTITY_ID)
            if isinstance(raw_ids, str):
                entity_ids = (raw_ids,)
            elif isinstance(raw_ids, list | tuple | set):
                entity_ids = tuple(str(eid) for eid in raw_ids)
            else:
                return
            for entity_id in entity_ids:
                session = self._sessions_by_speaker.get(entity_id)
                if session is None:
                    continue
                if service == SERVICE_VOLUME_MUTE:
                    if session.internal_mute_calls_in_flight == 0:
                        session.startup_mute_active = False
                elif service == "media_pause":
                    session.explicit_pause_requested = True
                else:
                    session.explicit_stop_requested = True
                    session.explicit_pause_requested = False

        self._unsub_call_service = self.hass.bus.async_listen(
            EVENT_CALL_SERVICE,
            _on_call_service,
            event_filter=_is_media_control_event,
        )

    def mark_pause_requested(self, speaker_entity_id: str) -> None:
        session = self._sessions_by_speaker.get(speaker_entity_id)
        if session is not None:
            session.explicit_pause_requested = True

    def clear_startup_mute(self, speaker_entity_id: str) -> None:
        session = self._sessions_by_speaker.get(speaker_entity_id)
        if session is not None:
            session.startup_mute_active = False

    async def _async_apply_startup_mute(self, session: ActivePlaybackSession) -> None:
        if session.startup_mute_active or session.pending_seek_offset is None:
            return
        state = self.hass.states.get(session.speaker_entity_id)
        if (
            not _is_music_assistant_speaker(state)
            or not speaker_supports_volume_mute(state)
            or (state is not None and state.attributes.get(ATTR_MEDIA_VOLUME_MUTED) is True)
            or not self.hass.services.has_service("media_player", SERVICE_VOLUME_MUTE)
        ):
            return
        session.startup_mute_active = True
        session.internal_mute_calls_in_flight += 1
        try:
            await self.hass.services.async_call(
                "media_player",
                SERVICE_VOLUME_MUTE,
                {
                    ATTR_ENTITY_ID: session.speaker_entity_id,
                    ATTR_MEDIA_VOLUME_MUTED: True,
                },
                blocking=True,
            )
        except HomeAssistantError as err:
            session.startup_mute_active = False
            _LOGGER.debug(
                "Failed to mute %s before startup seek: %s",
                session.speaker_entity_id,
                err,
            )
        finally:
            session.internal_mute_calls_in_flight = max(
                0, session.internal_mute_calls_in_flight - 1
            )

    async def _async_restore_startup_mute(self, session: ActivePlaybackSession) -> None:
        if not session.startup_mute_active:
            return
        session.startup_mute_active = False
        if not self.hass.services.has_service("media_player", SERVICE_VOLUME_MUTE):
            return
        session.internal_mute_calls_in_flight += 1
        try:
            await self.hass.services.async_call(
                "media_player",
                SERVICE_VOLUME_MUTE,
                {
                    ATTR_ENTITY_ID: session.speaker_entity_id,
                    ATTR_MEDIA_VOLUME_MUTED: False,
                },
                blocking=True,
            )
        except HomeAssistantError as err:
            _LOGGER.debug(
                "Failed to restore mute state on %s after seek: %s",
                session.speaker_entity_id,
                err,
            )
        finally:
            session.internal_mute_calls_in_flight = max(
                0, session.internal_mute_calls_in_flight - 1
            )
        if self._sessions_by_speaker.get(session.speaker_entity_id) is session:
            self._notify_session_listeners(session.speaker_entity_id, session)

    def _schedule_restore_startup_mute(self, session: ActivePlaybackSession) -> None:
        if session.startup_mute_active:
            self.hass.async_create_task(self._async_restore_startup_mute(session))

    def _maybe_cleanup_call_service_listener(self) -> None:
        if not self._sessions_by_speaker and self._unsub_call_service is not None:
            self._unsub_call_service()
            self._unsub_call_service = None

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
        self._cancel_pending_adoption(speaker_entity_id, remove_persisted=True)

        if chapter_index is not None and chapter_index < 0:
            raise PlaybackError(f"Invalid chapter index: {chapter_index}")

        client = entry.runtime_data.client
        other_speaker_session = self.get_session_for_entry(entry.entry_id)
        if (
            other_speaker_session is not None
            and other_speaker_session.speaker_entity_id != speaker_entity_id
        ):
            same_item_other = (
                other_speaker_session.library_item_id == item_id
                and other_speaker_session.episode_id == episode_id
            )
            await self.async_close_session(
                other_speaker_session.speaker_entity_id,
                write_progress=not (other_speaker_session.is_paused and same_item_other),
                stop_speaker=True,
            )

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
            self._maybe_trigger_reauth(entry.entry_id, err)
            raise PlaybackError(str(err)) from err

        if chapter_index is not None:
            if chapter_index >= len(session_data.chapters):
                await self._async_close_empty(client, entry.entry_id, session_data.session_id)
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
        self._ensure_stop_listener()
        self._ensure_call_service_listener()
        self._attach_state_listener(active)
        self._start_playing_wait_timer(active)
        if needs_seek:
            await self._async_apply_startup_mute(active)
        self._notify_session_listeners(speaker_entity_id, active)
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
        if session.awaiting_seek_target is not None:
            return session.awaiting_seek_target
        if session.is_paused and session.speaker_idled_on_pause:
            return session.last_valid_local_position
        current_time = now or dt_util.utcnow()
        state = self.hass.states.get(speaker_entity_id)
        pos = extract_whole_position(
            state,
            session.current_track,
            session.duration,
            now=current_time,
            extrapolate=True,
            position_offset=session.seek_position_base,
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

    def _start_playing_wait_timer(self, session: ActivePlaybackSession) -> None:
        self._cancel_playing_wait_timer(session)

        @callback
        def _on_timeout(_now: datetime) -> None:
            session.unsub_playing_wait = None
            self.hass.async_create_task(self._async_on_playing_wait_timeout(session))

        session.unsub_playing_wait = async_call_later(
            self.hass,
            PLAYING_WAIT_TIMEOUT_SECONDS,
            _on_timeout,
        )

    @staticmethod
    def _cancel_playing_wait_timer(session: ActivePlaybackSession) -> None:
        if session.unsub_playing_wait is not None:
            session.unsub_playing_wait()
            session.unsub_playing_wait = None

    def _start_seek_wait_timer(self, session: ActivePlaybackSession) -> None:
        self._cancel_seek_wait_timer(session)

        @callback
        def _on_seek_timeout(_now: datetime) -> None:
            session.unsub_seek_wait = None
            self.hass.async_create_task(self._async_on_seek_wait_timeout(session))

        session.unsub_seek_wait = async_call_later(
            self.hass,
            SEEK_SETTLE_TIMEOUT_SECONDS,
            _on_seek_timeout,
        )

    @staticmethod
    def _cancel_seek_wait_timer(session: ActivePlaybackSession) -> None:
        if session.unsub_seek_wait is not None:
            session.unsub_seek_wait()
            session.unsub_seek_wait = None

    async def _async_on_seek_wait_timeout(self, session: ActivePlaybackSession) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        if not session.seeking_in_flight and session.awaiting_seek_target is None:
            return
        target = session.awaiting_seek_target
        session.seeking_in_flight = False
        session.awaiting_seek_target = None
        await self._async_restore_startup_mute(session)
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return

        current_state = self.hass.states.get(session.speaker_entity_id)
        if current_state is None or current_state.state in STOPPED_STATES:
            _LOGGER.warning(
                "Speaker %s remained %s after seek for %s; closing ABS session %s "
                "without writing progress",
                session.speaker_entity_id,
                current_state.state if current_state is not None else "missing",
                session.library_item_id,
                session.session_id,
            )
            self._detach_session(session.speaker_entity_id)
            await self._async_close_detached_session(
                session,
                write_progress=False,
                final_position=None,
                time_listened=0.0,
            )
            return

        now = dt_util.utcnow()
        pos = extract_whole_position(
            current_state,
            session.current_track,
            session.duration,
            now=now,
            extrapolate=current_state.state == MediaPlayerState.PLAYING,
        )
        if target is not None and not _position_landed(pos, target):
            self._enter_read_only(
                session,
                f"speaker position ({pos}) did not reach seek target {target:.1f}s",
            )
            return

        if pos is not None:
            session.has_observed_position = True
            session.last_valid_local_position = pos
        session.sync_suppressed = False
        if current_state.state == MediaPlayerState.PLAYING:
            session.last_sync_at = now
            self._start_sync_timer(session)
        self._notify_session_listeners(session.speaker_entity_id, session)

    async def _async_on_playing_wait_timeout(self, session: ActivePlaybackSession) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        waiting = (
            not session.has_started_playing
            or session.reloading_track
            or (session.pending_seek_offset is not None and not session.is_paused)
        )
        if not waiting:
            return
        _LOGGER.warning(
            "Timed out waiting for %s to enter playing for %s; "
            "closing ABS session %s without writing progress",
            session.speaker_entity_id,
            session.library_item_id,
            session.session_id,
        )
        await self.async_close_session(session.speaker_entity_id, write_progress=False)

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
        self._schedule_restore_startup_mute(session)
        self._notify_session_listeners(session.speaker_entity_id, session)

    async def _async_patch_progress_fallback(
        self,
        session: ActivePlaybackSession,
        *,
        current_time: float,
    ) -> bool:
        try:
            await session.client.async_patch_progress(
                session.library_item_id,
                current_time=current_time,
                duration=session.duration,
                is_finished=False,
                episode_id=session.episode_id,
            )
        except AbsClientError as err:
            self._maybe_trigger_reauth(session.entry_id, err)
            _LOGGER.warning(
                "Failed fallback PATCH progress for %s: %s",
                session.library_item_id,
                err,
            )
            return False
        return True

    async def _async_sync_with_fallback(
        self,
        session: ActivePlaybackSession,
        *,
        current_time: float,
        time_listened: float,
    ) -> bool:
        try:
            await session.client.async_sync_session(
                session.session_id,
                current_time=current_time,
                time_listened=time_listened,
                duration=session.duration,
            )
            return True
        except AbsNotFoundError:
            return await self._async_patch_progress_fallback(session, current_time=current_time)
        except AbsClientError as err:
            self._maybe_trigger_reauth(session.entry_id, err)
            _LOGGER.warning("Failed to sync ABS session %s: %s", session.session_id, err)
            return False

    async def _async_sync_on_pause(
        self,
        session: ActivePlaybackSession,
        *,
        current_time: float,
        time_listened: float,
    ) -> None:
        synced = await self._async_sync_with_fallback(
            session,
            current_time=current_time,
            time_listened=time_listened,
        )
        if synced and session.is_paused:
            session.pause_synced = True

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

        if self._maybe_handle_post_seek_zero_reset(session, state, now):
            return

        pos = extract_whole_position(
            state,
            session.current_track,
            session.duration,
            now=now,
            extrapolate=True,
            position_offset=session.seek_position_base,
        )
        if pos is None:
            if not session.has_observed_position:
                self._enter_read_only(session, "speaker never reported media_position")
            return

        session.has_observed_position = True
        session.last_valid_local_position = pos
        time_listened = _elapsed_time_listened(session, now)
        session.last_sync_at = dt_util.as_utc(now)
        self._schedule_persist_snapshot(session)
        self._notify_session_listeners(session.speaker_entity_id, session)
        await self._async_sync_with_fallback(
            session,
            current_time=pos,
            time_listened=time_listened,
        )

    @staticmethod
    def _is_external_takeover(session: ActivePlaybackSession, new_state: State) -> bool:
        if not session.has_observed_our_stream and not session.has_started_playing:
            return False
        content_id = new_state.attributes.get(ATTR_MEDIA_CONTENT_ID)
        if not isinstance(content_id, str) or not content_id:
            return False
        if _matches_stream_url(content_id, session.stream_url):
            return False
        return not (
            session.reloading_track and _matches_stream_url(content_id, session.previous_stream_url)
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
        content_id = new_state.attributes.get(ATTR_MEDIA_CONTENT_ID)
        if _matches_stream_url(content_id, session.stream_url):
            session.has_observed_our_stream = True
        elif not session.has_observed_our_stream and not session.has_started_playing:
            if isinstance(content_id, str) and content_id:
                return
        elif self._is_external_takeover(session, new_state):
            self._handle_external_takeover(session, old_state, now)
            return

        new_status = new_state.state
        if new_status == MediaPlayerState.PLAYING:
            self._handle_playing_state(session, old_state, new_state, now)
        elif new_status == MediaPlayerState.PAUSED:
            self._handle_paused_state(session, old_state, new_state, now)
        elif new_status in STOPPED_STATES:
            self._handle_stopped_state(session, old_state, new_state, now)

    def _maybe_handle_post_seek_zero_reset(
        self,
        session: ActivePlaybackSession,
        state: State,
        now: datetime,
    ) -> bool:
        if (
            session.seek_position_base > 0.0
            or session.awaiting_seek_target is not None
            or session.pending_seek_offset is not None
            or session.reloading_track
            or session.last_seek_offset is None
            or session.last_seek_offset <= AGREEMENT_TOLERANCE_SECONDS
            or session.last_seek_at is None
        ):
            return False
        elapsed_since_seek = max(
            0.0,
            (dt_util.as_utc(now) - dt_util.as_utc(session.last_seek_at)).total_seconds(),
        )
        if elapsed_since_seek > 30.0:
            return False
        current_live_state = self.hass.states.get(session.speaker_entity_id)
        if current_live_state is not None and current_live_state is not state:
            return False
        raw_pos_attr = state.attributes.get(ATTR_MEDIA_POSITION)
        if raw_pos_attr is None:
            return False
        raw_pos = max(0.0, float(raw_pos_attr))
        if (
            raw_pos < session.last_seek_offset - AGREEMENT_TOLERANCE_SECONDS
            and raw_pos <= elapsed_since_seek + 2.0
        ):
            if _is_music_assistant_speaker(state):
                session.seek_position_base = session.last_seek_offset
                _LOGGER.debug(
                    "Detected Music Assistant post-seek position reset on %s "
                    "(reported %.1fs after seeking to %.1fs); applying %.1fs offset",
                    session.speaker_entity_id,
                    raw_pos,
                    session.last_seek_offset,
                    session.seek_position_base,
                )
                return False
            self._enter_read_only(
                session,
                f"speaker position reset to {raw_pos:.1f}s after seeking to "
                f"{session.last_seek_offset:.1f}s",
            )
            return True
        return False

    async def _async_clear_paused_idle_playlist(
        self,
        session: ActivePlaybackSession,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        if not (session.is_paused and session.speaker_idled_on_pause) or session.reloading_track:
            return
        state = self.hass.states.get(session.speaker_entity_id)
        if (
            state is None
            or state.state not in STOPPED_STATES
            or not speaker_supports_clear_playlist(state)
            or not _matches_stream_url(
                state.attributes.get(ATTR_MEDIA_CONTENT_ID), session.stream_url
            )
        ):
            return
        try:
            await self.hass.services.async_call(
                "media_player",
                "clear_playlist",
                {ATTR_ENTITY_ID: session.speaker_entity_id},
                blocking=True,
            )
        except HomeAssistantError as err:
            _LOGGER.debug(
                "Failed to clear paused playlist on %s: %s",
                session.speaker_entity_id,
                err,
            )

    async def _async_clear_closed_session_playlist(
        self,
        speaker_entity_id: str,
        expected_stream_url: str | None,
        *,
        allow_non_stopped: bool = False,
    ) -> None:
        if self._sessions_by_speaker.get(speaker_entity_id) is not None:
            return
        state = self.hass.states.get(speaker_entity_id)
        if (
            state is None
            or (not allow_non_stopped and state.state not in STOPPED_STATES)
            or not speaker_supports_clear_playlist(state)
            or not _matches_stream_url(
                state.attributes.get(ATTR_MEDIA_CONTENT_ID), expected_stream_url
            )
        ):
            return
        try:
            await self.hass.services.async_call(
                "media_player",
                "clear_playlist",
                {ATTR_ENTITY_ID: speaker_entity_id},
                blocking=True,
            )
        except HomeAssistantError as err:
            _LOGGER.debug(
                "Failed to clear closed session playlist on %s: %s",
                speaker_entity_id,
                err,
            )

    def _handle_external_takeover(
        self,
        session: ActivePlaybackSession,
        old_state: State | None,
        now: datetime,
    ) -> None:
        final_pos: float | None = None
        if (
            session.pending_seek_offset is None
            and session.awaiting_seek_target is None
            and not session.reloading_track
            and not (session.is_paused and session.speaker_idled_on_pause)
        ):
            final_pos = extract_whole_position(
                old_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=True,
                position_offset=session.seek_position_base,
            )
        if (
            final_pos is None
            and session.pending_seek_offset is None
            and session.awaiting_seek_target is None
        ):
            final_pos = session.last_valid_local_position
        time_listened = _elapsed_time_listened(session, now, state=old_state, require_playing=True)
        self._detach_session(session.speaker_entity_id)
        self.hass.async_create_task(
            self._async_close_detached_session(
                session,
                write_progress=not session.read_only and final_pos is not None,
                final_position=final_pos,
                time_listened=time_listened,
            )
        )

    def _handle_playing_state(
        self,
        session: ActivePlaybackSession,
        old_state: State | None,
        new_state: State,
        now: datetime,
    ) -> None:
        if session.seek_service_in_flight:
            self._cancel_playing_wait_timer(session)
            self._notify_session_listeners(session.speaker_entity_id, session)
            return
        was_idled_on_pause = session.speaker_idled_on_pause
        if old_state is None or old_state.state != MediaPlayerState.PLAYING:
            session.explicit_stop_requested = False
            session.explicit_pause_requested = False
        session.speaker_idled_on_pause = False
        if session.reloading_track:
            content_id = new_state.attributes.get(ATTR_MEDIA_CONTENT_ID)
            if content_id is not None and not _matches_stream_url(content_id, session.stream_url):
                return
            self._cancel_playing_wait_timer(session)
            session.reloading_track = False
            session.previous_stream_url = None
            if session.pending_seek_offset is None:
                session.has_started_playing = True
                session.is_paused = False
                session.pause_synced = False
                session.sync_suppressed = False
                pos = extract_whole_position(
                    new_state,
                    session.current_track,
                    session.duration,
                    now=now,
                    extrapolate=True,
                )
                if pos is not None and not session.read_only:
                    session.has_observed_position = True
                    session.last_valid_local_position = pos
                if not session.read_only:
                    session.last_sync_at = now
                    self._start_sync_timer(session)
                self._schedule_persist_snapshot(session)
                self._notify_session_listeners(session.speaker_entity_id, session)
                return

        self._cancel_playing_wait_timer(session)

        if session.awaiting_seek_target is not None:
            pos = extract_whole_position(
                new_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=True,
                position_offset=session.seek_position_base,
            )
            if _position_landed(pos, session.awaiting_seek_target):
                assert pos is not None
                self._cancel_seek_wait_timer(session)
                session.awaiting_seek_target = None
                session.seeking_in_flight = False
                session.has_started_playing = True
                session.is_paused = False
                session.pause_synced = False
                session.sync_suppressed = False
                session.has_observed_position = True
                session.last_valid_local_position = pos
                session.last_sync_at = now
                self._schedule_restore_startup_mute(session)
                self._start_sync_timer(session)
                self._schedule_persist_snapshot(session)
            self._notify_session_listeners(session.speaker_entity_id, session)
            return

        if session.seeking_in_flight:
            self._cancel_seek_wait_timer(session)
            session.seeking_in_flight = False
            session.sync_suppressed = False

        if (
            (
                (old_state is not None and old_state.state == MediaPlayerState.PAUSED)
                or was_idled_on_pause
            )
            and session.is_paused
            and session.pending_seek_offset is None
        ):
            was_pause_synced = session.pause_synced
            fallback_paused_pos = session.last_valid_local_position if was_idled_on_pause else None
            if was_idled_on_pause:
                session.seek_position_base = 0.0
                session.last_seek_offset = None
                session.last_seek_at = None
            session.is_paused = False
            session.pause_synced = False
            if session.read_only:
                self._notify_session_listeners(session.speaker_entity_id, session)
                return
            session.sync_suppressed = True
            local_pos = extract_whole_position(
                new_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=False,
                position_offset=session.seek_position_base,
            )
            if local_pos is None and not was_idled_on_pause:
                local_pos = extract_whole_position(
                    old_state,
                    session.current_track,
                    session.duration,
                    now=now,
                    extrapolate=False,
                    position_offset=session.seek_position_base,
                )
            if local_pos is None and not was_idled_on_pause:
                local_pos = session.last_valid_local_position
            self.hass.async_create_task(
                self._async_handle_direct_unpause(
                    session,
                    local_pos,
                    min_target_position=(fallback_paused_pos if not was_pause_synced else None),
                )
            )
            return

        if session.pending_seek_offset is not None:
            seek_offset = session.pending_seek_offset
            session.has_started_playing = True
            session.is_paused = False
            session.pause_synced = False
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
        session.pause_synced = False
        if not session.sync_suppressed and not session.read_only:
            if self._maybe_handle_post_seek_zero_reset(session, new_state, now):
                return
            pos = extract_whole_position(
                new_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=True,
                position_offset=session.seek_position_base,
            )
            if pos is not None:
                session.has_observed_position = True
                session.last_valid_local_position = pos
            if session.last_sync_at is None:
                session.last_sync_at = now
            self._start_sync_timer(session)
        self._schedule_persist_snapshot(session)
        self._notify_session_listeners(session.speaker_entity_id, session)

    def _handle_paused_state(
        self,
        session: ActivePlaybackSession,
        old_state: State | None,
        new_state: State,
        now: datetime,
        *,
        from_idle_on_pause: bool = False,
    ) -> None:
        self._stop_sync_timer(session)
        session.explicit_pause_requested = False
        session.speaker_idled_on_pause = from_idle_on_pause
        session.is_paused = True
        session.pause_synced = False
        self._schedule_restore_startup_mute(session)
        if from_idle_on_pause:
            if self._persisted_records.pop(session.speaker_entity_id, None) is not None:
                self.hass.async_create_task(self._async_save_persisted_records())
            if not session.seek_service_in_flight:
                self.hass.async_create_task(self._async_clear_paused_idle_playlist(session))
        if (
            session.read_only
            or session.sync_suppressed
            or session.pending_seek_offset is not None
            or session.awaiting_seek_target is not None
        ):
            if session.awaiting_seek_target is not None:
                _LOGGER.warning(
                    "Skipping pause progress sync on %s for %s: seek target %.1fs never landed",
                    session.speaker_entity_id,
                    session.library_item_id,
                    session.awaiting_seek_target,
                )
            self._notify_session_listeners(session.speaker_entity_id, session)
            return
        if from_idle_on_pause:
            if old_state is not None and self._maybe_handle_post_seek_zero_reset(
                session, old_state, now
            ):
                return
            pos = extract_whole_position(
                old_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=True,
                position_offset=session.seek_position_base,
            )
            if pos is None:
                pos = extract_whole_position(
                    new_state,
                    session.current_track,
                    session.duration,
                    now=now,
                    extrapolate=False,
                    position_offset=session.seek_position_base,
                )
        else:
            pos = extract_whole_position(
                new_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=False,
                position_offset=session.seek_position_base,
            )
            if pos is None:
                pos = extract_whole_position(
                    old_state,
                    session.current_track,
                    session.duration,
                    now=now,
                    extrapolate=True,
                    position_offset=session.seek_position_base,
                )
        if pos is None:
            pos = session.last_valid_local_position
        if pos is None:
            self._enter_read_only(session, "speaker never reported media_position")
            return
        session.has_observed_position = True
        session.last_valid_local_position = pos
        time_listened = _elapsed_time_listened(session, now, state=old_state, require_playing=True)
        session.last_sync_at = None
        self._notify_session_listeners(session.speaker_entity_id, session)
        self.hass.async_create_task(
            self._async_sync_on_pause(
                session,
                current_time=pos,
                time_listened=time_listened,
            )
        )

    def _handle_stopped_state(
        self,
        session: ActivePlaybackSession,
        old_state: State | None,
        new_state: State,
        now: datetime,
    ) -> None:
        if (
            not session.has_started_playing
            and old_state is not None
            and old_state.state == MediaPlayerState.BUFFERING
        ):
            _LOGGER.warning(
                "Speaker %s transitioned %s -> %s before playback started for %s; "
                "closing ABS session %s without writing progress",
                session.speaker_entity_id,
                old_state.state,
                new_state.state,
                session.library_item_id,
                session.session_id,
            )
            self._detach_session(session.speaker_entity_id)
            self.hass.async_create_task(
                self._async_clear_closed_session_playlist(
                    session.speaker_entity_id, session.stream_url
                )
            )
            self.hass.async_create_task(
                self._async_close_detached_session(
                    session,
                    write_progress=False,
                    final_position=None,
                    time_listened=0.0,
                )
            )
            return

        if not session.has_started_playing or session.reloading_track:
            return

        if (
            session.speaker_idled_on_pause
            and new_state.state == MediaPlayerState.IDLE
            and not session.explicit_stop_requested
        ):
            return

        if (
            session.explicit_pause_requested
            and new_state.state == MediaPlayerState.IDLE
            and not session.explicit_stop_requested
        ):
            self._handle_paused_state(
                session,
                old_state,
                new_state,
                now,
                from_idle_on_pause=True,
            )
            return

        if session.seeking_in_flight and not session.explicit_stop_requested:
            self._start_seek_wait_timer(session)
            self._notify_session_listeners(session.speaker_entity_id, session)
            return

        self._cancel_seek_wait_timer(session)
        self._stop_sync_timer(session)
        final_pos: float | None = None
        if session.pending_seek_offset is None and session.awaiting_seek_target is None:
            final_pos = extract_whole_position(
                old_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=True,
                position_offset=session.seek_position_base,
            )
            if final_pos is None:
                final_pos = session.last_valid_local_position
        time_listened = _elapsed_time_listened(session, now, state=old_state, require_playing=True)
        upcoming = self._detect_natural_track_end(
            session,
            old_state,
            new_state,
            final_pos=final_pos,
        )
        if upcoming is not None:
            session.reloading_track = True
            session.sync_suppressed = True
            session.is_paused = False
            self.hass.async_create_task(
                self._async_advance_to_next_track(
                    session,
                    upcoming,
                    final_position=final_pos,
                    time_listened=time_listened,
                )
            )
            return
        if final_pos is None and not session.read_only and not session.has_observed_position:
            self._enter_read_only(session, "speaker never reported media_position")
        self._detach_session(session.speaker_entity_id)
        self.hass.async_create_task(
            self._async_clear_closed_session_playlist(session.speaker_entity_id, session.stream_url)
        )
        self.hass.async_create_task(
            self._async_close_detached_session(
                session,
                write_progress=not session.read_only and final_pos is not None,
                final_position=final_pos,
                time_listened=time_listened,
            )
        )

    @staticmethod
    def _detect_natural_track_end(
        session: ActivePlaybackSession,
        old_state: State | None,
        new_state: State,
        *,
        final_pos: float | None,
    ) -> AbsAudioTrack | None:
        if (
            new_state.state != MediaPlayerState.IDLE
            or old_state is None
            or old_state.state != MediaPlayerState.PLAYING
            or session.is_paused
            or session.explicit_stop_requested
            or session.pending_seek_offset is not None
            or session.current_track.duration <= 0
            or final_pos is None
        ):
            return None
        upcoming = _next_track(session.audio_tracks, session.current_track)
        if upcoming is None:
            return None
        track_end = session.current_track.start_offset + session.current_track.duration
        tolerance = min(TRACK_END_TOLERANCE_SECONDS, session.current_track.duration / 2)
        if final_pos >= track_end - tolerance:
            return upcoming
        return None

    async def _async_reload_track(
        self,
        session: ActivePlaybackSession,
        next_track: AbsAudioTrack,
        *,
        pending_seek_offset: float | None = None,
        initial_local_position: float | None = None,
        on_play_media_error: Callable[[HomeAssistantError], Awaitable[None]],
    ) -> None:
        new_url = session.client.stream_url(session.session_id, next_track.index)
        session.previous_stream_url = session.stream_url
        session.current_track = next_track
        session.stream_url = new_url
        session.pending_seek_offset = pending_seek_offset
        session.seek_position_base = 0.0
        session.last_seek_offset = None
        session.last_seek_at = None
        session.reloading_track = True
        session.sync_suppressed = True
        session.is_paused = False
        session.pause_synced = False
        session.speaker_idled_on_pause = False
        if initial_local_position is not None:
            session.last_valid_local_position = initial_local_position
        if pending_seek_offset is not None:
            await self._async_apply_startup_mute(session)
        self._notify_session_listeners(session.speaker_entity_id, session)
        try:
            await self.hass.services.async_call(
                "media_player",
                "play_media",
                build_play_media_service_data(
                    self.hass,
                    session.speaker_entity_id,
                    new_url,
                    next_track.mime_type,
                ),
                blocking=True,
            )
        except HomeAssistantError as err:
            await on_play_media_error(err)
            return

        if (
            self._sessions_by_speaker.get(session.speaker_entity_id) is not session
            or not session.reloading_track
        ):
            return

        current_state = self.hass.states.get(session.speaker_entity_id)
        if (
            current_state is not None
            and current_state.state == MediaPlayerState.PLAYING
            and _matches_stream_url(
                current_state.attributes.get(ATTR_MEDIA_CONTENT_ID),
                session.stream_url,
            )
        ):
            await self._async_complete_track_reload(session, current_state)
        else:
            self._start_playing_wait_timer(session)

    async def _async_complete_track_reload(
        self,
        session: ActivePlaybackSession,
        state: State,
    ) -> None:
        self._cancel_playing_wait_timer(session)
        session.reloading_track = False
        session.previous_stream_url = None
        if session.pending_seek_offset is not None:
            seek_offset = session.pending_seek_offset
            session.pending_seek_offset = None
            if not speaker_supports_seek(state):
                self._enter_read_only(
                    session,
                    f"speaker does not support SEEK for offset {seek_offset:.1f}s",
                )
                return
            await self._async_perform_pending_seek(session, seek_offset)
            return
        session.sync_suppressed = False
        if not session.read_only:
            session.last_sync_at = dt_util.utcnow()
            self._start_sync_timer(session)
        self._notify_session_listeners(session.speaker_entity_id, session)

    async def _async_advance_to_next_track(
        self,
        session: ActivePlaybackSession,
        next_track: AbsAudioTrack,
        *,
        final_position: float | None,
        time_listened: float,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        if not session.read_only and final_position is not None:
            session.last_valid_local_position = final_position
            session.last_sync_at = dt_util.utcnow()
            await self._async_sync_with_fallback(
                session,
                current_time=final_position,
                time_listened=time_listened,
            )
            if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
                return

        async def _on_error(err: HomeAssistantError) -> None:
            _LOGGER.warning(
                "Failed to advance %s to track %s: %s",
                session.speaker_entity_id,
                next_track.index,
                err,
            )
            await self.async_close_session(
                session.speaker_entity_id,
                write_progress=not session.read_only and final_position is not None,
                final_position=final_position,
                time_listened=0.0,
            )

        await self._async_reload_track(
            session,
            next_track,
            initial_local_position=next_track.start_offset,
            on_play_media_error=_on_error,
        )

    async def _async_perform_pending_seek(
        self,
        session: ActivePlaybackSession,
        seek_offset: float,
        *,
        sync_if_paused: bool = False,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            await self._async_restore_startup_mute(session)
            return
        expected_whole_pos = session.current_track.start_offset + seek_offset
        needs_landing_check = seek_offset > SEEK_THRESHOLD_SECONDS
        session.seek_position_base = 0.0
        session.last_seek_offset = seek_offset
        session.last_seek_at = dt_util.utcnow()
        session.seeking_in_flight = True
        session.seek_service_in_flight = True
        session.sync_suppressed = True
        session.awaiting_seek_target = expected_whole_pos if needs_landing_check else None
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
            session.seek_service_in_flight = False
            self._cancel_seek_wait_timer(session)
            session.seeking_in_flight = False
            session.awaiting_seek_target = None
            await self._async_restore_startup_mute(session)
            if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
                return
            if session.is_paused:
                session.pending_seek_offset = seek_offset
                session.sync_suppressed = True
                if session.speaker_idled_on_pause:
                    await self._async_clear_paused_idle_playlist(session)
                self._notify_session_listeners(session.speaker_entity_id, session)
                return
            current_state = self.hass.states.get(session.speaker_entity_id)
            if current_state is None or current_state.state in STOPPED_STATES:
                _LOGGER.warning(
                    "Speaker %s entered %s after failed seek for %s (%s); "
                    "closing ABS session %s without writing progress",
                    session.speaker_entity_id,
                    current_state.state if current_state is not None else "missing",
                    session.library_item_id,
                    err,
                    session.session_id,
                )
                self._detach_session(session.speaker_entity_id)
                await self._async_clear_closed_session_playlist(
                    session.speaker_entity_id, session.stream_url
                )
                await self._async_close_detached_session(
                    session,
                    write_progress=False,
                    final_position=None,
                    time_listened=0.0,
                )
                return
            self._enter_read_only(session, f"media_seek failed: {err}")
            return
        finally:
            session.seek_service_in_flight = False

        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            await self._async_restore_startup_mute(session)
            return

        if session.is_paused and session.speaker_idled_on_pause:
            self._cancel_seek_wait_timer(session)
            session.seeking_in_flight = False
            session.awaiting_seek_target = None
            session.pending_seek_offset = seek_offset
            session.sync_suppressed = True
            await self._async_restore_startup_mute(session)
            await self._async_clear_paused_idle_playlist(session)
            self._notify_session_listeners(session.speaker_entity_id, session)
            return

        now = dt_util.utcnow()
        current_state = self.hass.states.get(session.speaker_entity_id)
        if current_state is None or current_state.state in (
            *STOPPED_STATES,
            MediaPlayerState.BUFFERING,
        ):
            self._start_seek_wait_timer(session)
            self._notify_session_listeners(session.speaker_entity_id, session)
            return

        is_paused = current_state.state == MediaPlayerState.PAUSED or session.is_paused
        if (
            needs_landing_check
            and not is_paused
            and _is_music_assistant_speaker(current_state)
            and session.last_seek_at is not None
        ):
            raw_pos_attr = current_state.attributes.get(ATTR_MEDIA_POSITION)
            if raw_pos_attr is not None:
                raw_pos = max(0.0, float(raw_pos_attr))
                elapsed_since_seek = max(
                    0.0,
                    (dt_util.as_utc(now) - dt_util.as_utc(session.last_seek_at)).total_seconds(),
                )
                if (
                    raw_pos < seek_offset - AGREEMENT_TOLERANCE_SECONDS
                    and raw_pos <= elapsed_since_seek + 2.0
                ):
                    session.seek_position_base = seek_offset

        pos = extract_whole_position(
            current_state,
            session.current_track,
            session.duration,
            now=now,
            extrapolate=not is_paused,
            position_offset=session.seek_position_base,
        )
        landed = not needs_landing_check or _position_landed(pos, expected_whole_pos)
        if not landed:
            session.seeking_in_flight = False
            self._start_seek_wait_timer(session)
            self._notify_session_listeners(session.speaker_entity_id, session)
            return

        self._cancel_seek_wait_timer(session)
        session.seeking_in_flight = False
        session.awaiting_seek_target = None
        await self._async_restore_startup_mute(session)
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        if pos is not None:
            session.has_observed_position = True
            session.last_valid_local_position = pos
        session.sync_suppressed = False
        if is_paused:
            session.is_paused = True
            session.pause_synced = False
            session.last_sync_at = None
            self._stop_sync_timer(session)
            if sync_if_paused and not session.read_only and pos is not None:
                await self._async_sync_on_pause(
                    session,
                    current_time=pos,
                    time_listened=0.0,
                )
            self._notify_session_listeners(session.speaker_entity_id, session)
            return

        session.is_paused = False
        session.pause_synced = False
        session.last_sync_at = now
        self._start_sync_timer(session)
        self._notify_session_listeners(session.speaker_entity_id, session)

    async def _async_check_remote_agreement(
        self,
        session: ActivePlaybackSession,
        local_position: float | None,
    ) -> tuple[bool, float]:
        remote_progress = await session.client.async_get_progress(
            session.library_item_id,
            session.episode_id,
        )
        remote_position = (
            0.0
            if remote_progress is None or remote_progress.is_finished
            else remote_progress.current_time
        )
        agrees = (
            local_position is not None
            and abs(local_position - remote_position) <= AGREEMENT_TOLERANCE_SECONDS
        )
        return agrees, remote_position

    async def _async_handle_direct_unpause(
        self,
        session: ActivePlaybackSession,
        local_position: float | None,
        *,
        min_target_position: float | None = None,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        try:
            _, remote_position = await self._async_check_remote_agreement(session, local_position)
        except AbsClientError as err:
            self._maybe_trigger_reauth(session.entry_id, err)
            _LOGGER.warning("Failed to fetch Remote Position on unpause: %s", err)
            return

        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return

        target_position = remote_position
        if min_target_position is not None and min_target_position > target_position:
            target_position = min_target_position
        agrees = (
            local_position is not None
            and abs(local_position - target_position) <= AGREEMENT_TOLERANCE_SECONDS
        )
        if agrees and local_position is not None:
            session.has_observed_position = True
            session.last_valid_local_position = local_position
            session.sync_suppressed = False
            session.last_sync_at = dt_util.utcnow()
            self._start_sync_timer(session)
            self._notify_session_listeners(session.speaker_entity_id, session)
            return

        await self.async_reconcile_to_position(session, target_position)

    async def async_resume_paused_session(self, speaker_entity_id: str) -> None:
        session = self._sessions_by_speaker.get(speaker_entity_id)
        if session is None:
            return
        if session.read_only:
            if session.speaker_idled_on_pause:
                session.speaker_idled_on_pause = False
                session.is_paused = False
                session.pause_synced = False

                async def _on_read_only_reload_error(err: HomeAssistantError) -> None:
                    raise err

                await self._async_reload_track(
                    session,
                    session.current_track,
                    pending_seek_offset=None,
                    on_play_media_error=_on_read_only_reload_error,
                )
                return
            session.is_paused = False
            session.pause_synced = False
            await self.hass.services.async_call(
                "media_player",
                "media_play",
                {ATTR_ENTITY_ID: speaker_entity_id},
                blocking=True,
            )
            return

        if session.pending_seek_offset is not None and not session.speaker_idled_on_pause:
            session.is_paused = False
            session.pause_synced = False
            session.sync_suppressed = True
            self._start_playing_wait_timer(session)
            await self.hass.services.async_call(
                "media_player",
                "media_play",
                {ATTR_ENTITY_ID: speaker_entity_id},
                blocking=True,
            )
            return

        now = dt_util.utcnow()
        if session.speaker_idled_on_pause:
            local_position = session.last_valid_local_position
        else:
            speaker_state = self.hass.states.get(speaker_entity_id)
            local_position = extract_whole_position(
                speaker_state,
                session.current_track,
                session.duration,
                now=now,
                extrapolate=False,
                position_offset=session.seek_position_base,
            )
            if local_position is None:
                local_position = session.last_valid_local_position

        try:
            agrees, remote_position = await self._async_check_remote_agreement(
                session, local_position
            )
        except AbsClientError as err:
            self._maybe_trigger_reauth(session.entry_id, err)
            raise PlaybackError(str(err)) from err

        if self._sessions_by_speaker.get(speaker_entity_id) is not session:
            return

        if session.speaker_idled_on_pause:
            target_position = (
                local_position if agrees and local_position is not None else remote_position
            )
            session.speaker_idled_on_pause = False
            session.is_paused = False
            session.pause_synced = False
            target_track, intra_offset = select_track_for_position(
                session.audio_tracks, target_position
            )
            needs_seek = intra_offset > SEEK_THRESHOLD_SECONDS

            async def _on_reload_error(err: HomeAssistantError) -> None:
                self._enter_read_only(session, f"play_media resume reload failed: {err}")

            await self._async_reload_track(
                session,
                target_track,
                pending_seek_offset=intra_offset if needs_seek else None,
                on_play_media_error=_on_reload_error,
            )
            return

        if agrees and local_position is not None:
            session.is_paused = False
            session.pause_synced = False
            session.has_observed_position = True
            session.last_valid_local_position = local_position
            session.sync_suppressed = False
            session.last_sync_at = dt_util.utcnow()
            await self.hass.services.async_call(
                "media_player",
                "media_play",
                {ATTR_ENTITY_ID: speaker_entity_id},
                blocking=True,
            )
            if self._sessions_by_speaker.get(speaker_entity_id) is session:
                self._start_sync_timer(session)
                self._notify_session_listeners(speaker_entity_id, session)
            return

        target_track, intra_offset = select_track_for_position(
            session.audio_tracks, remote_position
        )
        live_track_url = session.client.stream_url(session.session_id, target_track.index)
        if (
            target_track.index == session.current_track.index
            and session.stream_url == live_track_url
        ):
            current_state = self.hass.states.get(speaker_entity_id)
            session.sync_suppressed = True
            if speaker_supports_seek(current_state):
                session.seek_position_base = 0.0
                session.last_seek_offset = intra_offset
                session.last_seek_at = dt_util.utcnow()
                try:
                    await self.hass.services.async_call(
                        "media_player",
                        "media_seek",
                        {
                            ATTR_ENTITY_ID: speaker_entity_id,
                            ATTR_MEDIA_SEEK_POSITION: intra_offset,
                        },
                        blocking=True,
                    )
                except HomeAssistantError as err:
                    self._enter_read_only(session, f"media_seek failed: {err}")
                    session.is_paused = False
                    await self.hass.services.async_call(
                        "media_player",
                        "media_play",
                        {ATTR_ENTITY_ID: speaker_entity_id},
                        blocking=True,
                    )
                    return

                if self._sessions_by_speaker.get(speaker_entity_id) is not session:
                    return
                session.is_paused = False
                await self.hass.services.async_call(
                    "media_player",
                    "media_play",
                    {ATTR_ENTITY_ID: speaker_entity_id},
                    blocking=True,
                )
                if self._sessions_by_speaker.get(speaker_entity_id) is not session:
                    return
                post_now = dt_util.utcnow()
                post_state = self.hass.states.get(speaker_entity_id)
                pos = extract_whole_position(
                    post_state,
                    session.current_track,
                    session.duration,
                    now=post_now,
                    extrapolate=False,
                )
                if pos is not None:
                    session.has_observed_position = True
                    session.last_valid_local_position = pos
                session.sync_suppressed = False
                session.last_sync_at = post_now
                self._start_sync_timer(session)
                self._notify_session_listeners(speaker_entity_id, session)
                return

            session.pending_seek_offset = intra_offset
            session.is_paused = False
            session.pause_synced = False
            self._start_playing_wait_timer(session)
            await self.hass.services.async_call(
                "media_player",
                "media_play",
                {ATTR_ENTITY_ID: speaker_entity_id},
                blocking=True,
            )
            return

        session.is_paused = False
        await self.async_reconcile_to_position(session, remote_position)

    async def async_seek(self, speaker_entity_id: str, position: float) -> None:
        session = self._sessions_by_speaker.get(speaker_entity_id)
        if session is None:
            return
        target = max(0.0, position)
        if session.duration > 0:
            target = min(target, session.duration)
        self._stop_sync_timer(session)
        await self.async_reconcile_to_position(session, target, sync_if_paused=True)

    async def async_reconcile_to_position(
        self,
        session: ActivePlaybackSession,
        target_position: float,
        *,
        sync_if_paused: bool = False,
    ) -> None:
        if self._sessions_by_speaker.get(session.speaker_entity_id) is not session:
            return
        target_track, intra_offset = select_track_for_position(
            session.audio_tracks, target_position
        )
        live_track_url = session.client.stream_url(session.session_id, target_track.index)
        if (
            target_track.index == session.current_track.index
            and not session.speaker_idled_on_pause
            and session.stream_url == live_track_url
        ):
            current_state = self.hass.states.get(session.speaker_entity_id)
            if not speaker_supports_seek(current_state):
                if session.is_paused or (
                    current_state is not None and current_state.state == MediaPlayerState.PAUSED
                ):
                    session.pending_seek_offset = intra_offset
                    session.sync_suppressed = True
                    self._notify_session_listeners(session.speaker_entity_id, session)
                    return
                self._enter_read_only(
                    session,
                    f"speaker does not support SEEK to reconcile position {target_position:.1f}s",
                )
                return
            session.sync_suppressed = True
            await self._async_perform_pending_seek(
                session, intra_offset, sync_if_paused=sync_if_paused
            )
            return

        needs_seek = intra_offset > SEEK_THRESHOLD_SECONDS

        async def _on_error(err: HomeAssistantError) -> None:
            self._enter_read_only(session, f"play_media track reload failed: {err}")

        await self._async_reload_track(
            session,
            target_track,
            pending_seek_offset=intra_offset if needs_seek else None,
            on_play_media_error=_on_error,
        )

    async def _async_close_empty(
        self,
        client: AbsApiClient,
        entry_id: str,
        session_id: str,
    ) -> None:
        try:
            await client.async_close_session(session_id)
        except AbsNotFoundError:
            return
        except AbsClientError as err:
            self._maybe_trigger_reauth(entry_id, err)
            _LOGGER.warning("Failed to close ABS session %s: %s", session_id, err)

    def _capture_live_position_and_elapsed(
        self,
        session: ActivePlaybackSession,
        *,
        now: datetime | None = None,
    ) -> tuple[float | None, float]:
        if session.pending_seek_offset is not None or session.awaiting_seek_target is not None:
            return None, 0.0
        if session.is_paused and session.speaker_idled_on_pause:
            return session.last_valid_local_position, 0.0
        current_now = now or dt_util.utcnow()
        state = self.hass.states.get(session.speaker_entity_id)
        pos = extract_whole_position(
            state,
            session.current_track,
            session.duration,
            now=current_now,
            extrapolate=True,
            position_offset=session.seek_position_base,
        )
        if pos is None:
            pos = session.last_valid_local_position
        time_listened = _elapsed_time_listened(
            session, current_now, state=state, require_playing=True
        )
        return pos, time_listened

    def _detach_session(
        self,
        speaker_entity_id: str,
        *,
        keep_persisted: bool = False,
    ) -> ActivePlaybackSession | None:
        session = self._sessions_by_speaker.pop(speaker_entity_id, None)
        if session is None:
            return None
        if not keep_persisted and self._persisted_records.pop(speaker_entity_id, None) is not None:
            self.hass.async_create_task(self._async_save_persisted_records())
        self._maybe_cleanup_call_service_listener()
        session.cancel_timers_and_listeners()
        self._schedule_restore_startup_mute(session)
        self._notify_session_listeners(speaker_entity_id, None)
        return session

    async def _async_close_detached_session(
        self,
        session: ActivePlaybackSession,
        *,
        write_progress: bool,
        final_position: float | None,
        time_listened: float,
    ) -> None:
        if not write_progress or session.read_only or final_position is None:
            await self._async_close_empty(session.client, session.entry_id, session.session_id)
            return
        if session.is_paused:
            try:
                remote_progress = await session.client.async_get_progress(
                    session.library_item_id,
                    session.episode_id,
                )
            except AbsClientError as err:
                self._maybe_trigger_reauth(session.entry_id, err)
                if session.pause_synced:
                    await self._async_close_empty(
                        session.client, session.entry_id, session.session_id
                    )
                    return
            else:
                if remote_progress is not None and (
                    remote_progress.is_finished
                    or abs(final_position - remote_progress.current_time)
                    > AGREEMENT_TOLERANCE_SECONDS
                ):
                    await self._async_close_empty(
                        session.client, session.entry_id, session.session_id
                    )
                    return
        try:
            await session.client.async_close_session(
                session.session_id,
                current_time=final_position,
                time_listened=time_listened,
                duration=session.duration,
            )
        except AbsNotFoundError:
            await self._async_patch_progress_fallback(session, current_time=final_position)
        except AbsClientError as err:
            self._maybe_trigger_reauth(session.entry_id, err)
            _LOGGER.warning("Failed to close ABS session %s: %s", session.session_id, err)

    async def async_close_session(
        self,
        speaker_entity_id: str,
        *,
        write_progress: bool = True,
        final_position: float | None = None,
        time_listened: float | None = None,
        stop_speaker: bool = False,
        clear_playlist: bool = False,
        preserve_for_adoption: bool = False,
        expected_session_id: str | None = None,
    ) -> None:
        session = self._sessions_by_speaker.get(speaker_entity_id)
        if session is None:
            return
        if expected_session_id is not None and session.session_id != expected_session_id:
            return
        now = dt_util.utcnow()
        if final_position is None and write_progress:
            pos, live_elapsed = self._capture_live_position_and_elapsed(session, now=now)
            elapsed = live_elapsed if time_listened is None else time_listened
        else:
            pos = final_position
            elapsed = 0.0 if time_listened is None else time_listened

        should_preserve = (
            preserve_for_adoption
            and not stop_speaker
            and self._should_persist_for_adoption(session)
        )
        if should_preserve:
            await self._async_ensure_store_loaded()
            self._persisted_records[speaker_entity_id] = self._build_persisted_record(
                session, pos, now
            )
            await self._async_save_persisted_records()
        elif self._persisted_records.pop(speaker_entity_id, None) is not None:
            await self._async_save_persisted_records()

        self._detach_session(speaker_entity_id, keep_persisted=should_preserve)
        await self._async_restore_startup_mute(session)

        if stop_speaker:
            try:
                await self.hass.services.async_call(
                    "media_player",
                    "media_stop",
                    {ATTR_ENTITY_ID: speaker_entity_id},
                    blocking=True,
                )
            except HomeAssistantError as err:
                _LOGGER.warning(
                    "Failed to stop speaker %s during handoff: %s", speaker_entity_id, err
                )

        if (stop_speaker or clear_playlist) and not should_preserve:
            await self._async_clear_closed_session_playlist(
                speaker_entity_id,
                session.stream_url,
                allow_non_stopped=stop_speaker,
            )

        await self._async_close_detached_session(
            session,
            write_progress=write_progress,
            final_position=pos,
            time_listened=elapsed,
        )

    async def async_close_entry_sessions(self, entry_id: str) -> None:
        self._cancel_entry_pending_adoptions(entry_id)
        speaker_ids = [
            speaker_id
            for speaker_id, session in self._sessions_by_speaker.items()
            if session.entry_id == entry_id
        ]
        for speaker_id in speaker_ids:
            await self.async_close_session(
                speaker_id,
                write_progress=True,
                clear_playlist=True,
                preserve_for_adoption=True,
            )

    async def async_close_all_sessions(self) -> None:
        self._cancel_all_pending_adoptions()
        for speaker_id in list(self._sessions_by_speaker):
            await self.async_close_session(
                speaker_id,
                write_progress=True,
                clear_playlist=True,
                preserve_for_adoption=True,
            )


def get_playback_coordinator(hass: HomeAssistant) -> PlaybackCoordinator:
    domain_data = hass.data.setdefault(DOMAIN, {})
    coordinator = domain_data.get(DATA_COORDINATOR)
    if coordinator is None:
        coordinator = PlaybackCoordinator(hass)
        domain_data[DATA_COORDINATOR] = coordinator
    return coordinator
