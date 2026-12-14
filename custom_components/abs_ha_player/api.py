from __future__ import annotations

import base64
import json
import urllib.parse
from collections.abc import Collection
from typing import Any

import aiohttp

from .const import CLIENT_VERSION, NAME, SUPPORTED_MIME_TYPES, normalize_server_url
from .models import (
    AbsAudioTrack,
    AbsAuthor,
    AbsChapter,
    AbsLibrary,
    AbsLibraryItem,
    AbsListenerIdentity,
    AbsPlaybackSessionData,
    AbsPodcastEpisode,
    AbsProgress,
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


class AbsNotFoundError(AbsClientError):
    pass


class AbsNotAudiobookshelfError(AbsClientError):
    pass


def _parse_progress_entry(
    raw: dict[str, Any], *, item_id: str, episode_id: str | None
) -> AbsProgress:
    raw_episode = raw.get("episodeId")
    resolved_episode = str(raw_episode) if raw_episode else episode_id
    return AbsProgress(
        library_item_id=str(raw.get("libraryItemId") or item_id),
        episode_id=resolved_episode,
        current_time=float(raw.get("currentTime") or 0.0),
        duration=float(raw.get("duration") or 0.0),
        progress=float(raw.get("progress") or 0.0),
        is_finished=bool(raw.get("isFinished", False)),
        last_update=int(raw.get("lastUpdate") or 0),
    )


def resolve_latest_progress(
    payload: Any, *, item_id: str, episode_id: str | None = None
) -> AbsProgress | None:
    entries: list[dict[str, Any]] | None = None
    if isinstance(payload, list):
        entries = [entry for entry in payload if isinstance(entry, dict)]
    elif isinstance(payload, dict):
        for key in ("mediaProgress", "entries", "results"):
            nested = payload.get(key)
            if isinstance(nested, list):
                entries = [entry for entry in nested if isinstance(entry, dict)]
                break
        if entries is None:
            return _parse_progress_entry(payload, item_id=item_id, episode_id=episode_id)
    else:
        return None

    matched: list[dict[str, Any]] = []
    for entry in entries:
        entry_item = entry.get("libraryItemId")
        if entry_item is not None and str(entry_item) != item_id:
            continue
        entry_episode = entry.get("episodeId") or None
        if episode_id is None and entry_episode is not None:
            continue
        if episode_id is not None and str(entry_episode) != episode_id:
            continue
        matched.append(entry)

    if not matched:
        return None
    latest = max(matched, key=lambda entry: int(entry.get("lastUpdate") or 0))
    return _parse_progress_entry(latest, item_id=item_id, episode_id=episode_id)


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
    series_name = str(metadata.get("seriesName") or "").strip()
    series_sequence = str(raw.get("sequence") or "").strip()
    if not series_sequence and isinstance(metadata.get("series"), list):
        for raw_series in metadata["series"]:
            if isinstance(raw_series, dict) and raw_series.get("sequence"):
                series_sequence = str(raw_series["sequence"]).strip()
                break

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
        series_name=series_name,
        series_sequence=series_sequence,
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
        encoded_item = urllib.parse.quote(item_id, safe="")
        return f"{self._base_url}/api/items/{encoded_item}/cover"

    def stream_url(self, session_id: str, track_index: int) -> str:
        return f"{self._base_url}/public/session/{session_id}/track/{track_index}"

    async def async_get_cover(self, item_id: str) -> tuple[bytes, str]:
        if not item_id or "/" in item_id or "\\" in item_id or item_id in (".", ".."):
            raise AbsNotFoundError("Invalid Audiobookshelf item id", status=404)
        url = self.cover_url(item_id)
        headers: dict[str, str] | None = (
            {"Authorization": f"Bearer {self._api_key}"} if self._api_key else None
        )
        try:
            async with self._session.get(
                url,
                headers=headers,
                timeout=DEFAULT_TIMEOUT,
            ) as resp:
                if resp.status in (401, 403):
                    raise AbsAuthError(
                        f"Audiobookshelf rejected credentials with HTTP {resp.status}",
                        status=resp.status,
                    )
                if resp.status == 404:
                    raise AbsNotFoundError(
                        f"Audiobookshelf returned HTTP 404 for cover {item_id}",
                        status=404,
                    )
                if resp.status >= 400:
                    raise AbsClientError(
                        f"Audiobookshelf returned HTTP {resp.status} for cover {item_id}",
                        status=resp.status,
                    )
                body = await resp.read()
                raw_content_type = resp.headers.get("Content-Type") or "image/jpeg"
        except (aiohttp.ClientError, TimeoutError) as err:
            raise AbsConnectionError(f"Unable to reach {self._base_url}: {err}") from err

        content_type = raw_content_type.split(";", 1)[0].strip().lower()
        if "/" not in content_type:
            content_type = "image/jpeg"
        return body, content_type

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
                if resp.status == 404:
                    raise AbsNotFoundError(
                        f"Audiobookshelf returned HTTP 404 for {method} {path}",
                        status=404,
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
            raise AbsClientError("Audiobookshelf /api/me response missing Listener identity")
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

    async def async_get_progress(
        self, item_id: str, episode_id: str | None = None
    ) -> AbsProgress | None:
        path = (
            f"/api/me/progress/{item_id}/{episode_id}"
            if episode_id
            else f"/api/me/progress/{item_id}"
        )
        try:
            payload = await self._request("GET", path)
        except AbsNotFoundError:
            return None
        return resolve_latest_progress(payload, item_id=item_id, episode_id=episode_id)

    async def async_start_playback_session(
        self,
        item_id: str,
        *,
        episode_id: str | None = None,
        device_id: str = "abs-ha-player",
        media_player: str = "home-assistant",
    ) -> AbsPlaybackSessionData:
        path = (
            f"/api/items/{item_id}/play/{episode_id}"
            if episode_id
            else f"/api/items/{item_id}/play"
        )
        payload = await self._request_json_dict(
            "POST",
            path,
            json_body={
                "deviceInfo": {
                    "clientName": NAME,
                    "clientVersion": CLIENT_VERSION,
                    "deviceId": device_id,
                },
                "mediaPlayer": media_player,
                "forceDirectPlay": True,
                "supportedMimeTypes": list(SUPPORTED_MIME_TYPES),
            },
        )
        session_id = str(payload.get("id") or "")
        if not session_id:
            raise AbsClientError("Audiobookshelf playback session response missing id")

        raw_tracks = payload.get("audioTracks")
        if not isinstance(raw_tracks, list) or not raw_tracks:
            raise AbsClientError("Audiobookshelf playback session response missing audioTracks")

        tracks: list[AbsAudioTrack] = []
        running_offset = 0.0
        for idx, raw_track in enumerate(raw_tracks, start=1):
            if not isinstance(raw_track, dict):
                continue
            track_index = int(raw_track.get("index") or idx)
            track_duration = float(raw_track.get("duration") or 0.0)
            start_offset = float(
                raw_track["startOffset"]
                if raw_track.get("startOffset") is not None
                else running_offset
            )
            running_offset = start_offset + track_duration
            tracks.append(
                AbsAudioTrack(
                    index=track_index,
                    start_offset=start_offset,
                    duration=track_duration,
                    title=str(raw_track.get("title") or f"Track {track_index}"),
                    mime_type=str(raw_track.get("mimeType") or "audio/mpeg"),
                    content_url=str(raw_track.get("contentUrl") or ""),
                )
            )

        if not tracks:
            raise AbsClientError(
                "Audiobookshelf playback session response had no valid audioTracks"
            )

        chapters = _parse_chapters(payload.get("chapters"))
        duration = float(payload.get("duration") or 0.0)
        if duration <= 0.0:
            duration = sum(track.duration for track in tracks)

        return AbsPlaybackSessionData(
            session_id=session_id,
            library_item_id=str(payload.get("libraryItemId") or item_id),
            episode_id=str(payload["episodeId"]) if payload.get("episodeId") else episode_id,
            media_type=str(payload.get("mediaType") or "book"),
            display_title=str(payload.get("displayTitle") or ""),
            display_author=str(payload.get("displayAuthor") or ""),
            duration=duration,
            current_time=float(payload.get("currentTime") or 0.0),
            audio_tracks=tuple(tracks),
            chapters=chapters,
        )

    async def async_sync_session(
        self,
        session_id: str,
        *,
        current_time: float,
        time_listened: float,
        duration: float,
    ) -> None:
        await self._request(
            "POST",
            f"/api/session/{session_id}/sync",
            json_body={
                "currentTime": max(0.0, current_time),
                "timeListened": max(0.0, time_listened),
                "duration": max(0.0, duration),
            },
        )

    async def async_close_session(
        self,
        session_id: str,
        *,
        current_time: float | None = None,
        time_listened: float | None = None,
        duration: float | None = None,
    ) -> None:
        body: dict[str, Any]
        if current_time is None:
            body = {}
        else:
            body = {
                "currentTime": max(0.0, current_time),
                "timeListened": max(0.0, time_listened or 0.0),
                "duration": max(0.0, duration or 0.0),
            }
        await self._request("POST", f"/api/session/{session_id}/close", json_body=body)

    async def async_patch_progress(
        self,
        item_id: str,
        *,
        current_time: float,
        duration: float,
        is_finished: bool = False,
        episode_id: str | None = None,
    ) -> None:
        path = (
            f"/api/me/progress/{item_id}/{episode_id}"
            if episode_id
            else f"/api/me/progress/{item_id}"
        )
        await self._request(
            "PATCH",
            path,
            json_body={
                "currentTime": max(0.0, current_time),
                "duration": max(0.0, duration),
                "isFinished": is_finished,
            },
        )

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

    async def _async_get_paginated(
        self,
        path: str,
        *,
        base_params: dict[str, str],
        page_size: int = DEFAULT_PAGE_SIZE,
        unpaginated_key: str | None = None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        page = 0
        fetched_raw = 0

        while True:
            params = {
                **base_params,
                "limit": str(page_size),
                "page": str(page),
            }
            payload = await self._request_json_dict("GET", path, params=params)
            unpaginated = unpaginated_key is not None and isinstance(
                payload.get(unpaginated_key), list
            )
            raw_results = payload.get(unpaginated_key) if unpaginated else payload.get("results")
            if not isinstance(raw_results, list) or not raw_results:
                break

            fetched_raw += len(raw_results)
            results.extend(raw for raw in raw_results if isinstance(raw, dict))

            if unpaginated:
                break
            total_raw = payload.get("total")
            returned_limit = int(payload.get("limit", page_size) or 0)
            if returned_limit == 0:
                break
            if total_raw is not None and fetched_raw >= int(total_raw):
                break
            if len(raw_results) < returned_limit:
                break
            page += 1

        return results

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
        base_params: dict[str, str] = {"minified": "1"}
        if sort:
            base_params["sort"] = sort
            base_params["desc"] = "1" if desc else "0"
        if filter_group and filter_value is not None:
            base_params["filter"] = _encode_library_filter(filter_group, filter_value)

        raw_results = await self._async_get_paginated(
            f"/api/libraries/{library_id}/items",
            base_params=base_params,
            page_size=page_size,
        )
        items: list[AbsLibraryItem] = []
        for raw in raw_results:
            item = _parse_library_item(raw)
            if item is None:
                continue
            if audio_only and item.media_type == "book" and not item.has_playable_audio:
                continue
            items.append(item)
        return items

    async def async_get_library_series(
        self,
        library_id: str,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
        audio_only: bool = True,
    ) -> list[AbsSeries]:
        raw_results = await self._async_get_paginated(
            f"/api/libraries/{library_id}/series",
            base_params={"minified": "1", "sort": "name", "desc": "0"},
            page_size=page_size,
        )
        series_list: list[AbsSeries] = []
        for raw in raw_results:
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
        return series_list

    async def async_get_library_authors(
        self,
        library_id: str,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> list[AbsAuthor]:
        raw_authors = await self._async_get_paginated(
            f"/api/libraries/{library_id}/authors",
            base_params={"sort": "name", "desc": "0"},
            page_size=page_size,
            unpaginated_key="authors",
        )
        authors: list[AbsAuthor] = []
        for raw in raw_authors:
            author_id = str(raw.get("id") or "")
            name = str(raw.get("name") or "").strip()
            if not author_id or not name:
                continue
            num_books = int(raw.get("numBooks") or 0)
            authors.append(AbsAuthor(author_id=author_id, name=name, num_books=num_books))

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
