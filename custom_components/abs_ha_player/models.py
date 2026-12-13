from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .api import AbsApiClient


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
class AbsChapter:
    index: int
    title: str
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class AbsPodcastEpisode:
    episode_id: str
    library_item_id: str
    title: str
    published_at: int
    duration: float
    chapters: tuple[AbsChapter, ...] = ()


@dataclass(frozen=True, slots=True)
class AbsLibraryItem:
    item_id: str
    library_id: str
    media_type: str
    title: str
    title_ignore_prefix: str = ""
    author_name: str = ""
    duration: float = 0.0
    num_audio_files: int = 0
    num_chapters: int = 0
    chapters: tuple[AbsChapter, ...] = ()
    episodes: tuple[AbsPodcastEpisode, ...] = ()
    recent_episode: AbsPodcastEpisode | None = None
    progress_last_update: int = 0

    @property
    def has_playable_audio(self) -> bool:
        if self.media_type == "book":
            return self.duration > 0 and self.num_audio_files > 0
        if self.media_type == "podcast":
            return self.recent_episode is not None or bool(self.episodes)
        return False


@dataclass(frozen=True, slots=True)
class AbsSeries:
    series_id: str
    name: str
    books: tuple[AbsLibraryItem, ...] = ()


@dataclass(frozen=True, slots=True)
class AbsAuthor:
    author_id: str
    name: str
    num_books: int = 0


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


type AbsConfigEntry = ConfigEntry[AbsRuntimeData]
