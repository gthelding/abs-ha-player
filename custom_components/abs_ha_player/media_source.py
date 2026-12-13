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
from .api import AbsClientError
from .const import DOMAIN, NAME
from .models import (
    AbsAuthor,
    AbsChapter,
    AbsConfigEntry,
    AbsLibrary,
    AbsLibraryItem,
    AbsPodcastEpisode,
    AbsSeries,
)
from .playback import PlaybackError, get_playback_coordinator

NON_ALPHA_BUCKET = "non_alpha"


def _format_timestamp(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _bucket_sort_title(item: AbsLibraryItem) -> str:
    return (item.title_ignore_prefix or item.title).strip()


def _bucket_key_for_item(item: AbsLibraryItem) -> str:
    title = _bucket_sort_title(item)
    if title:
        first = title[0].upper()
        if "A" <= first <= "Z":
            return first
    return NON_ALPHA_BUCKET


def _is_valid_bucket_key(bucket_key: str) -> bool:
    return bucket_key == NON_ALPHA_BUCKET or (len(bucket_key) == 1 and "A" <= bucket_key <= "Z")


def _bucket_label(bucket_key: str) -> str:
    return "#" if bucket_key == NON_ALPHA_BUCKET else bucket_key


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
    def _get_enabled_library(entry: AbsConfigEntry, library_id: str) -> AbsLibrary:
        for library in entry.runtime_data.libraries:
            if library.library_id == library_id:
                return library
        raise BrowseError(f"Audiobookshelf library is not enabled: {library_id}")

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

    @staticmethod
    def _build_continue_listening_node(entry: AbsConfigEntry) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"continue/{entry.entry_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.PLAYLIST,
            title="Continue Listening",
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.TRACK,
        )

    @staticmethod
    def _build_book_node(entry: AbsConfigEntry, item: AbsLibraryItem) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"item/{entry.entry_id}/{item.item_id}",
            media_class=MediaClass.ALBUM,
            media_content_type=MediaType.ALBUM,
            title=item.title,
            can_play=True,
            can_expand=True,
            children_media_class=MediaClass.TRACK,
            thumbnail=entry.runtime_data.client.cover_url(item.item_id),
        )

    @staticmethod
    def _build_episode_node(
        entry: AbsConfigEntry,
        item_id: str,
        episode: AbsPodcastEpisode,
        *,
        show_title: str | None = None,
    ) -> BrowseMediaSource:
        title = f"{show_title} - {episode.title}" if show_title else episode.title
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"episode/{entry.entry_id}/{item_id}/{episode.episode_id}",
            media_class=MediaClass.EPISODE,
            media_content_type=MediaType.EPISODE,
            title=title,
            can_play=True,
            can_expand=False,
            thumbnail=entry.runtime_data.client.cover_url(item_id),
        )

    @staticmethod
    def _build_chapter_node(
        entry: AbsConfigEntry, item_id: str, chapter: AbsChapter
    ) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"chapter/{entry.entry_id}/{item_id}/{chapter.index}",
            media_class=MediaClass.TRACK,
            media_content_type=MediaType.TRACK,
            title=f"{chapter.title} ({_format_timestamp(chapter.start)})",
            can_play=True,
            can_expand=False,
            thumbnail=entry.runtime_data.client.cover_url(item_id),
        )

    @staticmethod
    def _build_series_node(
        entry: AbsConfigEntry, library_id: str, series: AbsSeries
    ) -> BrowseMediaSource:
        thumbnail = (
            entry.runtime_data.client.cover_url(series.books[0].item_id) if series.books else None
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"series/{entry.entry_id}/{library_id}/{series.series_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.ALBUM,
            title=series.name,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.ALBUM,
            thumbnail=thumbnail,
        )

    @staticmethod
    def _build_author_node(
        entry: AbsConfigEntry, library_id: str, author: AbsAuthor
    ) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"author/{entry.entry_id}/{library_id}/{author.author_id}",
            media_class=MediaClass.ARTIST,
            media_content_type=MediaType.ARTIST,
            title=author.name,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.ALBUM,
        )

    @staticmethod
    def _build_podcast_node(entry: AbsConfigEntry, show: AbsLibraryItem) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"podcast/{entry.entry_id}/{show.item_id}",
            media_class=MediaClass.PODCAST,
            media_content_type=MediaType.PODCAST,
            title=show.title,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.EPISODE,
            thumbnail=entry.runtime_data.client.cover_url(show.item_id),
        )

    def _build_listener_children(self, entry: AbsConfigEntry) -> list[BrowseMediaSource]:
        return [
            self._build_continue_listening_node(entry),
            *(self._build_library_node(entry, library) for library in entry.runtime_data.libraries),
        ]

    async def _async_browse_continue_listening(self, entry: AbsConfigEntry) -> BrowseMediaSource:
        try:
            items = await entry.runtime_data.client.async_get_items_in_progress(
                enabled_library_ids=entry.runtime_data.enabled_library_ids
            )
        except AbsClientError as err:
            raise BrowseError(str(err)) from err

        children: list[BrowseMediaSource] = []
        for item in items:
            if item.media_type == "book":
                children.append(self._build_book_node(entry, item))
            elif item.media_type == "podcast" and item.recent_episode is not None:
                children.append(
                    self._build_episode_node(
                        entry,
                        item.item_id,
                        item.recent_episode,
                        show_title=item.title,
                    )
                )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"continue/{entry.entry_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.PLAYLIST,
            title="Continue Listening",
            can_play=False,
            can_expand=True,
            children=children,
            children_media_class=MediaClass.TRACK,
        )

    @staticmethod
    def _build_category_node(
        entry: AbsConfigEntry,
        library: AbsLibrary,
        category: str,
        title: str,
        media_content_type: MediaType,
        children_media_class: MediaClass,
    ) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"category/{entry.entry_id}/{library.library_id}/{category}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=media_content_type,
            title=title,
            can_play=False,
            can_expand=True,
            children_media_class=children_media_class,
        )

    async def _async_browse_library(
        self, entry: AbsConfigEntry, library_id: str
    ) -> BrowseMediaSource:
        library = self._get_enabled_library(entry, library_id)
        if library.media_type == "book":
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"library/{entry.entry_id}/{library.library_id}",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.ALBUM,
                title=library.name,
                can_play=False,
                can_expand=True,
                children=[
                    self._build_category_node(
                        entry,
                        library,
                        "in_progress",
                        "In Progress",
                        MediaType.ALBUM,
                        MediaClass.ALBUM,
                    ),
                    self._build_category_node(
                        entry, library, "series", "Series", MediaType.ALBUM, MediaClass.DIRECTORY
                    ),
                    self._build_category_node(
                        entry, library, "authors", "Authors", MediaType.ARTIST, MediaClass.ARTIST
                    ),
                    self._build_category_node(
                        entry,
                        library,
                        "all_books",
                        "All Books",
                        MediaType.ALBUM,
                        MediaClass.DIRECTORY,
                    ),
                ],
                children_media_class=MediaClass.DIRECTORY,
            )

        if library.media_type == "podcast":
            try:
                shows = await entry.runtime_data.client.async_get_library_items(
                    library.library_id,
                    sort="media.metadata.title",
                    audio_only=False,
                )
            except AbsClientError as err:
                raise BrowseError(str(err)) from err

            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"library/{entry.entry_id}/{library.library_id}",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.PODCAST,
                title=library.name,
                can_play=False,
                can_expand=True,
                children=[
                    self._build_podcast_node(entry, show)
                    for show in shows
                    if show.media_type == "podcast"
                ],
                children_media_class=MediaClass.PODCAST,
            )

        raise BrowseError(f"Unsupported Audiobookshelf library media type: {library.media_type}")

    async def _async_browse_category(
        self, entry: AbsConfigEntry, library_id: str, category: str
    ) -> BrowseMediaSource:
        library = self._get_enabled_library(entry, library_id)
        if library.media_type != "book":
            raise BrowseError(f"Library {library_id} is not an audiobook library")

        if category == "in_progress":
            try:
                items = await entry.runtime_data.client.async_get_library_items(
                    library.library_id,
                    filter_group="progress",
                    filter_value="in-progress",
                    audio_only=True,
                )
            except AbsClientError as err:
                raise BrowseError(str(err)) from err

            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"category/{entry.entry_id}/{library.library_id}/in_progress",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.ALBUM,
                title="In Progress",
                can_play=False,
                can_expand=True,
                children=[self._build_book_node(entry, item) for item in items],
                children_media_class=MediaClass.ALBUM,
            )

        if category == "series":
            try:
                series_list = await entry.runtime_data.client.async_get_library_series(
                    library.library_id, audio_only=True
                )
            except AbsClientError as err:
                raise BrowseError(str(err)) from err

            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"category/{entry.entry_id}/{library.library_id}/series",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.ALBUM,
                title="Series",
                can_play=False,
                can_expand=True,
                children=[
                    self._build_series_node(entry, library.library_id, series)
                    for series in series_list
                ],
                children_media_class=MediaClass.DIRECTORY,
            )

        if category == "authors":
            try:
                authors = await entry.runtime_data.client.async_get_library_authors(
                    library.library_id
                )
            except AbsClientError as err:
                raise BrowseError(str(err)) from err

            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"category/{entry.entry_id}/{library.library_id}/authors",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.ARTIST,
                title="Authors",
                can_play=False,
                can_expand=True,
                children=[
                    self._build_author_node(entry, library.library_id, author) for author in authors
                ],
                children_media_class=MediaClass.ARTIST,
            )

        if category == "all_books":
            try:
                books = await entry.runtime_data.client.async_get_library_items(
                    library.library_id,
                    sort="media.metadata.title",
                    audio_only=True,
                )
            except AbsClientError as err:
                raise BrowseError(str(err)) from err

            present_keys = {_bucket_key_for_item(book) for book in books}
            ordered_keys = sorted(key for key in present_keys if key != NON_ALPHA_BUCKET)
            if NON_ALPHA_BUCKET in present_keys:
                ordered_keys.append(NON_ALPHA_BUCKET)

            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"category/{entry.entry_id}/{library.library_id}/all_books",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.ALBUM,
                title="All Books",
                can_play=False,
                can_expand=True,
                children=[
                    BrowseMediaSource(
                        domain=DOMAIN,
                        identifier=f"bucket/{entry.entry_id}/{library.library_id}/{key}",
                        media_class=MediaClass.DIRECTORY,
                        media_content_type=MediaType.ALBUM,
                        title=_bucket_label(key),
                        can_play=False,
                        can_expand=True,
                        children_media_class=MediaClass.ALBUM,
                    )
                    for key in ordered_keys
                ],
                children_media_class=MediaClass.DIRECTORY,
            )

        raise BrowseError(f"Unsupported Audiobookshelf category: {category}")

    async def _async_browse_series(
        self, entry: AbsConfigEntry, library_id: str, series_id: str
    ) -> BrowseMediaSource:
        library = self._get_enabled_library(entry, library_id)
        if library.media_type != "book":
            raise BrowseError(f"Library {library_id} is not an audiobook library")

        try:
            series_list = await entry.runtime_data.client.async_get_library_series(
                library.library_id, audio_only=True
            )
        except AbsClientError as err:
            raise BrowseError(str(err)) from err

        matched = next((s for s in series_list if s.series_id == series_id), None)
        if matched is None:
            raise BrowseError(f"Audiobookshelf series not found: {series_id}")

        books = list(matched.books)
        if not books:
            try:
                books = await entry.runtime_data.client.async_get_library_items(
                    library.library_id,
                    filter_group="series",
                    filter_value=series_id,
                    audio_only=True,
                )
            except AbsClientError as err:
                raise BrowseError(str(err)) from err

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"series/{entry.entry_id}/{library.library_id}/{series_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.ALBUM,
            title=matched.name,
            can_play=False,
            can_expand=True,
            children=[self._build_book_node(entry, book) for book in books],
            children_media_class=MediaClass.ALBUM,
            thumbnail=(entry.runtime_data.client.cover_url(books[0].item_id) if books else None),
        )

    async def _async_browse_author(
        self, entry: AbsConfigEntry, library_id: str, author_id: str
    ) -> BrowseMediaSource:
        library = self._get_enabled_library(entry, library_id)
        if library.media_type != "book":
            raise BrowseError(f"Library {library_id} is not an audiobook library")

        try:
            books = await entry.runtime_data.client.async_get_library_items(
                library.library_id,
                filter_group="authors",
                filter_value=author_id,
                sort="media.metadata.title",
                audio_only=True,
            )
        except AbsClientError as err:
            raise BrowseError(str(err)) from err

        title = books[0].author_name if books and books[0].author_name else "Author"
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"author/{entry.entry_id}/{library.library_id}/{author_id}",
            media_class=MediaClass.ARTIST,
            media_content_type=MediaType.ARTIST,
            title=title,
            can_play=False,
            can_expand=True,
            children=[self._build_book_node(entry, book) for book in books],
            children_media_class=MediaClass.ALBUM,
        )

    async def _async_browse_bucket(
        self, entry: AbsConfigEntry, library_id: str, bucket_key: str
    ) -> BrowseMediaSource:
        library = self._get_enabled_library(entry, library_id)
        if library.media_type != "book":
            raise BrowseError(f"Library {library_id} is not an audiobook library")
        if not _is_valid_bucket_key(bucket_key):
            raise BrowseError(f"Unsupported Audiobookshelf bucket: {bucket_key}")

        try:
            books = await entry.runtime_data.client.async_get_library_items(
                library.library_id,
                sort="media.metadata.title",
                audio_only=True,
            )
        except AbsClientError as err:
            raise BrowseError(str(err)) from err

        bucket_books = [book for book in books if _bucket_key_for_item(book) == bucket_key]
        bucket_books.sort(key=lambda book: _bucket_sort_title(book).casefold())

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"bucket/{entry.entry_id}/{library.library_id}/{bucket_key}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.ALBUM,
            title=_bucket_label(bucket_key),
            can_play=False,
            can_expand=True,
            children=[self._build_book_node(entry, book) for book in bucket_books],
            children_media_class=MediaClass.ALBUM,
        )

    async def _async_browse_book(self, entry: AbsConfigEntry, item_id: str) -> BrowseMediaSource:
        try:
            book = await entry.runtime_data.client.async_get_item(item_id)
        except AbsClientError as err:
            raise BrowseError(str(err)) from err

        if book.library_id not in entry.runtime_data.enabled_library_ids:
            raise BrowseError(f"Audiobookshelf item library is not enabled: {item_id}")
        if book.media_type != "book" or not book.has_playable_audio:
            raise BrowseError(f"Audiobookshelf item is not a playable audiobook: {item_id}")

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"item/{entry.entry_id}/{book.item_id}",
            media_class=MediaClass.ALBUM,
            media_content_type=MediaType.ALBUM,
            title=book.title,
            can_play=True,
            can_expand=True,
            children=[
                self._build_chapter_node(entry, book.item_id, chapter) for chapter in book.chapters
            ],
            children_media_class=MediaClass.TRACK,
            thumbnail=entry.runtime_data.client.cover_url(book.item_id),
        )

    async def _async_browse_podcast(self, entry: AbsConfigEntry, item_id: str) -> BrowseMediaSource:
        try:
            podcast = await entry.runtime_data.client.async_get_item(item_id)
        except AbsClientError as err:
            raise BrowseError(str(err)) from err

        if podcast.library_id not in entry.runtime_data.enabled_library_ids:
            raise BrowseError(f"Audiobookshelf podcast library is not enabled: {item_id}")
        if podcast.media_type != "podcast":
            raise BrowseError(f"Audiobookshelf item is not a podcast: {item_id}")

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"podcast/{entry.entry_id}/{podcast.item_id}",
            media_class=MediaClass.PODCAST,
            media_content_type=MediaType.PODCAST,
            title=podcast.title,
            can_play=False,
            can_expand=True,
            children=[
                self._build_episode_node(entry, podcast.item_id, episode)
                for episode in podcast.episodes
            ],
            children_media_class=MediaClass.EPISODE,
            thumbnail=entry.runtime_data.client.cover_url(podcast.item_id),
        )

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

        if len(parts) == 2 and parts[0] == "continue":
            entry = self._get_loaded_entry(parts[1])
            return await self._async_browse_continue_listening(entry)

        if len(parts) == 3 and parts[0] == "library":
            entry = self._get_loaded_entry(parts[1])
            return await self._async_browse_library(entry, parts[2])

        if len(parts) == 4 and parts[0] == "category":
            entry = self._get_loaded_entry(parts[1])
            return await self._async_browse_category(entry, parts[2], parts[3])

        if len(parts) == 4 and parts[0] == "series":
            entry = self._get_loaded_entry(parts[1])
            return await self._async_browse_series(entry, parts[2], parts[3])

        if len(parts) == 4 and parts[0] == "author":
            entry = self._get_loaded_entry(parts[1])
            return await self._async_browse_author(entry, parts[2], parts[3])

        if len(parts) == 4 and parts[0] == "bucket":
            entry = self._get_loaded_entry(parts[1])
            return await self._async_browse_bucket(entry, parts[2], parts[3])

        if len(parts) == 3 and parts[0] == "item":
            entry = self._get_loaded_entry(parts[1])
            return await self._async_browse_book(entry, parts[2])

        if len(parts) == 3 and parts[0] == "podcast":
            entry = self._get_loaded_entry(parts[1])
            return await self._async_browse_podcast(entry, parts[2])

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
