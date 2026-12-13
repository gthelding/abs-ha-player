from __future__ import annotations

import base64
import json
import urllib.parse
from collections.abc import Collection
from typing import Any

import aiohttp

from .const import normalize_server_url
from .models import (
    AbsAuthor,
    AbsChapter,
    AbsLibrary,
    AbsLibraryItem,
    AbsListenerIdentity,
    AbsPodcastEpisode,
    AbsSeries,
    AbsServerStatus,
)

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=15)
DEFAULT_PAGE_SIZE = 200


def _encode_library_filter(group: str, value: str) -> str:
    b64 = base64.b64encode(value.encode("utf-8")).decode("ascii")
    return f"{group}.{urllib.parse.quote(b64, safe='')}"


class AbsClientError(Exception):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class AbsConnectionError(AbsClientError):
    pass


class AbsAuthError(AbsClientError):
    pass


class AbsNotAudiobookshelfError(AbsClientError):
    pass


def _is_audio_library(media_type: str, stats: dict[str, Any]) -> bool:
    if media_type not in ("book", "podcast"):
        return False
    total_duration = float(stats.get("totalDuration") or 0.0)
    if total_duration <= 0:
        return False
    audio_count = stats.get("numAudioFiles", stats.get("numAudioTracks"))
    return audio_count is None or int(audio_count) > 0


def _parse_chapters(raw_chapters: Any) -> tuple[AbsChapter, ...]:
    if not isinstance(raw_chapters, list):
        return ()
    chapters: list[AbsChapter] = []
    for idx, raw in enumerate(raw_chapters):
        if not isinstance(raw, dict):
            continue
        start = float(raw.get("start") or 0.0)
        end = float(raw.get("end") or start)
        title = str(raw.get("title") or "").strip() or f"Chapter {idx + 1}"
        chapters.append(AbsChapter(index=idx, title=title, start=start, end=end))
    return tuple(chapters)


def _parse_episode(raw: Any, *, default_item_id: str = "") -> AbsPodcastEpisode | None:
    if not isinstance(raw, dict):
        return None
    episode_id = str(raw.get("id") or "")
    if not episode_id:
        return None
    item_id = str(raw.get("libraryItemId") or default_item_id)
    title = str(raw.get("title") or "").strip() or episode_id
    published_at = int(raw.get("publishedAt") or raw.get("addedAt") or 0)
    audio_file = raw.get("audioFile")
    duration_raw = raw.get("duration")
    if duration_raw is None and isinstance(audio_file, dict):
        duration_raw = audio_file.get("duration")
    duration = float(duration_raw or 0.0)
    return AbsPodcastEpisode(
        episode_id=episode_id,
        library_item_id=item_id,
        title=title,
        published_at=published_at,
        duration=duration,
        chapters=_parse_chapters(raw.get("chapters")),
    )


def _parse_library_item(raw: Any) -> AbsLibraryItem | None:
    if not isinstance(raw, dict):
        return None
    item_id = str(raw.get("id") or "")
    library_id = str(raw.get("libraryId") or "")
    media_type = str(raw.get("mediaType") or "")
    if not item_id or not library_id or media_type not in ("book", "podcast"):
        return None

    media = raw.get("media")
    if not isinstance(media, dict):
        media = {}
    metadata = media.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}

    title = str(metadata.get("title") or "").strip() or item_id
    title_ignore_prefix = str(metadata.get("titleIgnorePrefix") or "").strip()
    author_name = str(metadata.get("authorName") or metadata.get("author") or "").strip()

    duration = float(media.get("duration") or 0.0)
    num_audio_files_raw = media.get("numAudioFiles")
    if num_audio_files_raw is not None:
        num_audio_files = int(num_audio_files_raw)
    elif isinstance(media.get("audioFiles"), list):
        num_audio_files = len(media["audioFiles"])
    elif media.get("numTracks") is not None:
        num_audio_files = int(media["numTracks"])
    elif isinstance(media.get("tracks"), list):
        num_audio_files = len(media["tracks"])
    else:
        num_audio_files = 0

    if media.get("numTracks") is not None and int(media["numTracks"]) <= 0:
        num_audio_files = 0

    chapters = _parse_chapters(media.get("chapters"))
    num_chapters = int(media.get("numChapters") or len(chapters))

    raw_episodes = media.get("episodes")
    episodes: list[AbsPodcastEpisode] = []
    if isinstance(raw_episodes, list):
        for raw_ep in raw_episodes:
            parsed_ep = _parse_episode(raw_ep, default_item_id=item_id)
            if parsed_ep is not None:
                episodes.append(parsed_ep)
    episodes.sort(key=lambda ep: ep.published_at, reverse=True)

    recent_episode = _parse_episode(raw.get("recentEpisode"), default_item_id=item_id)
    progress_last_update = int(raw.get("progressLastUpdate") or 0)

    return AbsLibraryItem(
        item_id=item_id,
        library_id=library_id,
        media_type=media_type,
        title=title,
        title_ignore_prefix=title_ignore_prefix,
        author_name=author_name,
        duration=duration,
        num_audio_files=num_audio_files,
        num_chapters=num_chapters,
        chapters=chapters,
        episodes=tuple(episodes),
        recent_episode=recent_episode,
        progress_last_update=progress_last_update,
    )


class AbsApiClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        api_key: str = "",
    ) -> None:
        self._session = session
        self._base_url = normalize_server_url(base_url)
        self._api_key = api_key

    @property
    def base_url(self) -> str:
        return self._base_url

    def cover_url(self, item_id: str) -> str:
        return f"{self._base_url}/api/items/{item_id}/cover"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self._base_url}{path}"
        headers: dict[str, str] = {}
        if authenticated:
            headers["Authorization"] = f"Bearer {self._api_key}"

        try:
            async with self._session.request(
                method,
                url,
                headers=headers or None,
                params=params,
                json=json_body,
                timeout=DEFAULT_TIMEOUT,
            ) as resp:
                if resp.status in (401, 403):
                    raise AbsAuthError(
                        f"Audiobookshelf rejected credentials with HTTP {resp.status}",
                        status=resp.status,
                    )
                if resp.status >= 400:
                    raise AbsClientError(
                        f"Audiobookshelf returned HTTP {resp.status} for {method} {path}",
                        status=resp.status,
                    )
                raw_text = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise AbsConnectionError(f"Unable to reach {self._base_url}: {err}") from err

        if not raw_text:
            return None
        try:
            return json.loads(raw_text)
        except json.JSONDecodeError:
            return raw_text

    async def _request_json_dict(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = await self._request(
            method,
            path,
            authenticated=authenticated,
            params=params,
            json_body=json_body,
        )
        if not isinstance(payload, dict):
            raise AbsClientError(f"Expected JSON object from {method} {path}")
        return payload

    async def async_get_status(self) -> AbsServerStatus:
        payload = await self._request("GET", "/status", authenticated=False)
        if not isinstance(payload, dict) or payload.get("app") != "audiobookshelf":
            raise AbsNotAudiobookshelfError(
                f"Server at {self._base_url} is not an Audiobookshelf instance"
            )
        return AbsServerStatus(
            app=str(payload["app"]),
            server_version=str(payload.get("serverVersion") or ""),
            is_init=bool(payload.get("isInit", True)),
        )

    async def async_get_me(self) -> AbsListenerIdentity:
        payload = await self._request_json_dict("GET", "/api/me")
        user_id = payload.get("id")
        username = payload.get("username")
        if not user_id or not username:
            raise AbsClientError("Audiobookshelf /api/me response missing user identity")
        return AbsListenerIdentity(
            user_id=str(user_id),
            username=str(username),
            user_type=str(payload.get("type") or "user"),
        )

    async def async_get_library_stats(self, library_id: str) -> dict[str, Any]:
        return await self._request_json_dict("GET", f"/api/libraries/{library_id}/stats")

    async def async_get_libraries(self, *, audio_only: bool = True) -> list[AbsLibrary]:
        payload = await self._request_json_dict(
            "GET", "/api/libraries", params={"include": "stats"}
        )
        raw_libraries = payload.get("libraries")
        if not isinstance(raw_libraries, list):
            raise AbsClientError("Audiobookshelf /api/libraries response missing libraries list")

        libraries: list[AbsLibrary] = []
        for raw in raw_libraries:
            if not isinstance(raw, dict):
                continue
            library_id = str(raw.get("id") or "")
            name = str(raw.get("name") or "")
            media_type = str(raw.get("mediaType") or "")
            if not library_id or not name:
                continue

            stats = raw.get("stats")
            if not isinstance(stats, dict):
                stats = await self.async_get_library_stats(library_id)

            if audio_only and not _is_audio_library(media_type, stats):
                continue

            total_duration = float(stats.get("totalDuration") or 0.0)
            num_audio_files = int(stats.get("numAudioFiles", stats.get("numAudioTracks", 0)) or 0)
            libraries.append(
                AbsLibrary(
                    library_id=library_id,
                    name=name,
                    media_type=media_type,
                    total_duration=total_duration,
                    num_audio_files=num_audio_files,
                )
            )
        return libraries

    async def async_get_items_in_progress(
        self,
        *,
        limit: int | None = None,
        enabled_library_ids: Collection[str] | None = None,
    ) -> list[AbsLibraryItem]:
        params = {"limit": str(limit)} if limit is not None else None
        payload = await self._request_json_dict("GET", "/api/me/items-in-progress", params=params)
        raw_items = payload.get("libraryItems")
        if not isinstance(raw_items, list):
            return []

        enabled_set = set(enabled_library_ids) if enabled_library_ids is not None else None
        items: list[AbsLibraryItem] = []
        for raw in raw_items:
            item = _parse_library_item(raw)
            if item is None:
                continue
            if enabled_set is not None and item.library_id not in enabled_set:
                continue
            if item.media_type == "book" and not item.has_playable_audio:
                continue
            if item.media_type == "podcast" and item.recent_episode is None:
                continue
            items.append(item)
        return items

    async def async_get_library_items(
        self,
        library_id: str,
        *,
        filter_group: str | None = None,
        filter_value: str | None = None,
        sort: str | None = None,
        desc: bool = False,
        page_size: int = DEFAULT_PAGE_SIZE,
        audio_only: bool = True,
    ) -> list[AbsLibraryItem]:
        items: list[AbsLibraryItem] = []
        page = 0
        fetched_raw = 0

        while True:
            params: dict[str, str] = {
                "minified": "1",
                "limit": str(page_size),
                "page": str(page),
            }
            if sort:
                params["sort"] = sort
                params["desc"] = "1" if desc else "0"
            if filter_group and filter_value is not None:
                params["filter"] = _encode_library_filter(filter_group, filter_value)

            payload = await self._request_json_dict(
                "GET", f"/api/libraries/{library_id}/items", params=params
            )
            raw_results = payload.get("results")
            if not isinstance(raw_results, list) or not raw_results:
                break

            fetched_raw += len(raw_results)
            for raw in raw_results:
                item = _parse_library_item(raw)
                if item is None:
                    continue
                if audio_only and item.media_type == "book" and not item.has_playable_audio:
                    continue
                items.append(item)

            total_raw = payload.get("total")
            returned_limit = int(payload.get("limit", page_size) or 0)
            if returned_limit == 0:
                break
            if total_raw is not None and fetched_raw >= int(total_raw):
                break
            if len(raw_results) < returned_limit:
                break
            page += 1

        return items

    async def async_get_library_series(
        self,
        library_id: str,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
        audio_only: bool = True,
    ) -> list[AbsSeries]:
        series_list: list[AbsSeries] = []
        page = 0
        fetched_raw = 0

        while True:
            params = {
                "minified": "1",
                "sort": "name",
                "desc": "0",
                "limit": str(page_size),
                "page": str(page),
            }
            payload = await self._request_json_dict(
                "GET", f"/api/libraries/{library_id}/series", params=params
            )
            raw_results = payload.get("results")
            if not isinstance(raw_results, list) or not raw_results:
                break

            fetched_raw += len(raw_results)
            for raw in raw_results:
                if not isinstance(raw, dict):
                    continue
                series_id = str(raw.get("id") or "")
                name = str(raw.get("name") or "").strip()
                if not series_id or not name:
                    continue

                raw_books = raw.get("books")
                books: list[AbsLibraryItem] = []
                if isinstance(raw_books, list):
                    for raw_book in raw_books:
                        book = _parse_library_item(raw_book)
                        if book is None:
                            continue
                        if audio_only and not book.has_playable_audio:
                            continue
                        books.append(book)
                    if audio_only and not books:
                        continue
                elif audio_only and float(raw.get("totalDuration") or 0.0) <= 0:
                    continue

                series_list.append(AbsSeries(series_id=series_id, name=name, books=tuple(books)))

            total_raw = payload.get("total")
            returned_limit = int(payload.get("limit", page_size) or 0)
            if returned_limit == 0:
                break
            if total_raw is not None and fetched_raw >= int(total_raw):
                break
            if len(raw_results) < returned_limit:
                break
            page += 1

        return series_list

    async def async_get_library_authors(
        self,
        library_id: str,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> list[AbsAuthor]:
        authors: list[AbsAuthor] = []
        page = 0
        fetched_raw = 0

        while True:
            params = {
                "sort": "name",
                "desc": "0",
                "limit": str(page_size),
                "page": str(page),
            }
            payload = await self._request_json_dict(
                "GET", f"/api/libraries/{library_id}/authors", params=params
            )

            unpaginated = isinstance(payload.get("authors"), list)
            raw_authors = payload.get("authors") if unpaginated else payload.get("results")
            if not isinstance(raw_authors, list) or not raw_authors:
                break

            fetched_raw += len(raw_authors)
            for raw in raw_authors:
                if not isinstance(raw, dict):
                    continue
                author_id = str(raw.get("id") or "")
                name = str(raw.get("name") or "").strip()
                if not author_id or not name:
                    continue
                num_books = int(raw.get("numBooks") or 0)
                authors.append(AbsAuthor(author_id=author_id, name=name, num_books=num_books))

            if unpaginated:
                break
            total_raw = payload.get("total")
            returned_limit = int(payload.get("limit", page_size) or 0)
            if returned_limit == 0:
                break
            if total_raw is not None and fetched_raw >= int(total_raw):
                break
            if len(raw_authors) < returned_limit:
                break
            page += 1

        authors.sort(key=lambda author: author.name.casefold())
        return authors

    async def async_get_item(self, item_id: str) -> AbsLibraryItem:
        payload = await self._request_json_dict(
            "GET", f"/api/items/{item_id}", params={"expanded": "1"}
        )
        item = _parse_library_item(payload)
        if item is None:
            raise AbsClientError(f"Audiobookshelf /api/items/{item_id} returned invalid item")
        return item
