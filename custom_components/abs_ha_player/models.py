from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .api import AbsApiClient
    from .playback import PlaybackCoordinator


@dataclass(frozen=True, slots=True)
class AbsServerStatus:
    app: str
    server_version: str
    is_init: bool


@dataclass(frozen=True, slots=True)
class AbsListenerIdentity:
    user_id: str
    username: str
    user_type: str


@dataclass(frozen=True, slots=True)
class AbsLibrary:
    library_id: str
    name: str
    media_type: str
    total_duration: float
    num_audio_files: int


@dataclass(frozen=True, slots=True)
class AbsProgress:
    library_item_id: str
    episode_id: str | None
    current_time: float
    duration: float
    progress: float
    is_finished: bool
    last_update: int = 0


@dataclass(frozen=True, slots=True)
class AbsAudioTrack:
    index: int
    start_offset: float
    duration: float
    title: str
    mime_type: str
    content_url: str = ""


@dataclass(frozen=True, slots=True)
class AbsChapter:
    id: int
    start: float
    end: float
    title: str


@dataclass(frozen=True, slots=True)
class AbsPlaybackSessionData:
    session_id: str
    library_item_id: str
    episode_id: str | None
    media_type: str
    display_title: str
    display_author: str
    duration: float
    current_time: float
    audio_tracks: tuple[AbsAudioTrack, ...]
    chapters: tuple[AbsChapter, ...]


@dataclass(slots=True)
class AbsRuntimeData:
    entry_id: str
    server_url: str
    user_id: str
    username: str
    client: AbsApiClient
    enabled_library_ids: tuple[str, ...]
    libraries: tuple[AbsLibrary, ...]
    bound_speakers: tuple[str, ...]
    coordinator: PlaybackCoordinator


type AbsConfigEntry = ConfigEntry[AbsRuntimeData]
