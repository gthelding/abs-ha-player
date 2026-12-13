from __future__ import annotations

from homeassistant.components.media_player import BrowseError, MediaClass, MediaType
from homeassistant.components.media_source.error import Unresolvable
from homeassistant.components.media_source.models import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
)
from homeassistant.core import HomeAssistant

from . import get_loaded_entries
from .const import DOMAIN, NAME
from .models import AbsConfigEntry, AbsLibrary
from .playback import PlaybackError, get_playback_coordinator


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    return AbsMediaSource(hass)


class AbsMediaSource(MediaSource):
    name = NAME

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass

    def _get_loaded_entry(self, entry_id: str) -> AbsConfigEntry:
        for entry in get_loaded_entries(self.hass):
            if entry.entry_id == entry_id:
                return entry
        raise BrowseError(f"Audiobookshelf listener entry not found: {entry_id}")

    @staticmethod
    def _build_library_node(entry: AbsConfigEntry, library: AbsLibrary) -> BrowseMediaSource:
        is_podcast = library.media_type == "podcast"
        media_type = MediaType.PODCAST if is_podcast else MediaType.ALBUM
        children_class = MediaClass.PODCAST if is_podcast else MediaClass.ALBUM
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"library/{entry.entry_id}/{library.library_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=media_type,
            title=library.name,
            can_play=False,
            can_expand=True,
            children_media_class=children_class,
        )

    @staticmethod
    def _build_listener_node(entry: AbsConfigEntry) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"listener/{entry.entry_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.APP,
            title=entry.title,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.DIRECTORY,
        )

    def _build_listener_children(self, entry: AbsConfigEntry) -> list[BrowseMediaSource]:
        return [
            self._build_library_node(entry, library) for library in entry.runtime_data.libraries
        ]

    async def async_browse_listener_root(
        self, entry: AbsConfigEntry, *, identifier: str | None = None
    ) -> BrowseMediaSource:
        node_identifier = f"listener/{entry.entry_id}" if identifier is None else identifier
        title = NAME if node_identifier == "" else entry.title
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=node_identifier,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.APP,
            title=title,
            can_play=False,
            can_expand=True,
            children=self._build_listener_children(entry),
            children_media_class=MediaClass.DIRECTORY,
        )

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        identifier = item.identifier or ""
        if not identifier:
            entries = sorted(
                get_loaded_entries(self.hass),
                key=lambda entry: (entry.title.lower(), entry.entry_id),
            )
            if len(entries) == 1:
                return await self.async_browse_listener_root(entries[0], identifier="")
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier="",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.APP,
                title=NAME,
                can_play=False,
                can_expand=True,
                children=[self._build_listener_node(entry) for entry in entries],
                children_media_class=MediaClass.DIRECTORY,
            )

        parts = identifier.split("/")
        if len(parts) == 2 and parts[0] == "listener":
            entry = self._get_loaded_entry(parts[1])
            return await self.async_browse_listener_root(entry)

        raise BrowseError(f"Unsupported Audiobookshelf media identifier: {identifier}")

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        identifier = item.identifier or ""
        parts = identifier.split("/")
        if not parts:
            raise Unresolvable(f"Unable to resolve Audiobookshelf media identifier: {identifier}")

        kind = parts[0]
        entry_id: str
        item_id: str
        episode_id: str | None = None
        chapter_index: int | None = None

        if kind == "item" and len(parts) == 3:
            _, entry_id, item_id = parts
        elif kind == "chapter" and len(parts) == 4:
            _, entry_id, item_id, raw_chapter = parts
            try:
                chapter_index = int(raw_chapter)
            except ValueError as err:
                raise Unresolvable(f"Invalid chapter index: {raw_chapter}") from err
        elif kind == "episode" and len(parts) == 4:
            _, entry_id, item_id, episode_id = parts
        else:
            raise Unresolvable(f"Unable to resolve Audiobookshelf media identifier: {identifier}")

        try:
            entry = self._get_loaded_entry(entry_id)
        except BrowseError as err:
            raise Unresolvable(str(err)) from err

        coordinator = get_playback_coordinator(self.hass)
        try:
            _, play_media = await coordinator.async_prepare_session(
                entry,
                item.target_media_player,
                item_id,
                episode_id=episode_id,
                chapter_index=chapter_index,
            )
        except PlaybackError as err:
            raise Unresolvable(str(err)) from err

        return play_media
