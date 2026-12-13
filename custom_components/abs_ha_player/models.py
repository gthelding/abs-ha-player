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
