from __future__ import annotations

import base64
import json
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

import aiohttp
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL


@dataclass
class FakeAbsRequest:
    method: str
    url: URL
    payload: Any
    headers: dict[str, str]


@dataclass
class FakeAbsLibrary:
    id: str
    name: str
    media_type: str = "book"
    total_duration: float = 36000.0
    num_audio_files: int = 10
    total_items: int = 5
    total_size: int = 500_000_000


@dataclass
class FakeAbsChapter:
    title: str
    start: float
    end: float


@dataclass
class FakeAbsEpisode:
    id: str
    title: str
    published_at: int
    duration: float = 1800.0
    added_at: int | None = None
    mime_type: str = "audio/mpeg"


@dataclass
class FakeAbsItem:
    id: str
    library_id: str
    title: str
    media_type: str = "book"
    title_ignore_prefix: str = ""
    author_id: str = ""
    author_name: str = ""
    series_id: str = ""
    series_name: str = ""
    series_sequence: str = ""
    duration: float = 3600.0
    num_audio_files: int = 1
    chapters: list[FakeAbsChapter] = field(default_factory=list)
    episodes: list[FakeAbsEpisode] = field(default_factory=list)
    in_progress: bool = False
    progress_last_update: int = 0
    recent_episode_id: str | None = None
    ebook_format: str | None = None

    def to_minified_json(self) -> dict[str, Any]:
        if self.media_type == "podcast":
            return {
                "id": self.id,
                "libraryId": self.library_id,
                "mediaType": "podcast",
                "media": {
                    "id": f"pod-{self.id}",
                    "metadata": {
                        "title": self.title,
                        "author": self.author_name,
                    },
                    "coverPath": f"/covers/{self.id}.jpg",
                    "numEpisodes": len(self.episodes),
                },
            }
        metadata: dict[str, Any] = {
            "title": self.title,
            "titleIgnorePrefix": self.title_ignore_prefix or self.title,
            "authorName": self.author_name,
        }
        if self.series_name:
            metadata["seriesName"] = (
                f"{self.series_name} #{self.series_sequence}"
                if self.series_sequence
                else self.series_name
            )
        return {
            "id": self.id,
            "libraryId": self.library_id,
            "mediaType": "book",
            "media": {
                "id": f"book-{self.id}",
                "metadata": metadata,
                "coverPath": f"/covers/{self.id}.jpg",
                "numTracks": self.num_audio_files,
                "numAudioFiles": self.num_audio_files,
                "numChapters": len(self.chapters),
                "duration": self.duration,
                "ebookFormat": self.ebook_format,
            },
        }

    def to_expanded_json(self) -> dict[str, Any]:
        if self.media_type == "podcast":
            return {
                "id": self.id,
                "libraryId": self.library_id,
                "mediaType": "podcast",
                "media": {
                    "id": f"pod-{self.id}",
                    "metadata": {
                        "title": self.title,
                        "author": self.author_name,
                    },
                    "coverPath": f"/covers/{self.id}.jpg",
                    "episodes": [
                        {
                            "id": ep.id,
                            "libraryItemId": self.id,
                            "title": ep.title,
                            "publishedAt": ep.published_at,
                            "addedAt": ep.added_at if ep.added_at is not None else ep.published_at,
                            "duration": ep.duration,
                            "audioFile": {
                                "mimeType": ep.mime_type,
                                "duration": ep.duration,
                            },
                            "audioTrack": {
                                "index": 1,
                                "startOffset": 0.0,
                                "duration": ep.duration,
                                "mimeType": ep.mime_type,
                            },
                            "chapters": [],
                        }
                        for ep in self.episodes
                    ],
                },
            }

        audio_files = [
            {
                "index": idx + 1,
                "duration": self.duration / self.num_audio_files if self.num_audio_files else 0.0,
                "mimeType": "audio/mpeg",
            }
            for idx in range(self.num_audio_files)
        ]
        tracks = [
            {
                "index": idx + 1,
                "startOffset": idx
                * (self.duration / self.num_audio_files if self.num_audio_files else 0.0),
                "duration": self.duration / self.num_audio_files if self.num_audio_files else 0.0,
                "title": f"Track {idx + 1}",
                "mimeType": "audio/mpeg",
            }
            for idx in range(self.num_audio_files)
        ]
        return {
            "id": self.id,
            "libraryId": self.library_id,
            "mediaType": "book",
            "media": {
                "id": f"book-{self.id}",
                "metadata": {
                    "title": self.title,
                    "titleIgnorePrefix": self.title_ignore_prefix or self.title,
                    "authorName": self.author_name,
                },
                "coverPath": f"/covers/{self.id}.jpg",
                "duration": self.duration,
                "audioFiles": audio_files,
                "tracks": tracks,
                "chapters": [
                    {
                        "id": idx,
                        "start": chapter.start,
                        "end": chapter.end,
                        "title": chapter.title,
                    }
                    for idx, chapter in enumerate(self.chapters)
                ],
                "ebookFormat": self.ebook_format,
            },
        }


@dataclass
class FakeAbsUser:
    user_id: str
    username: str
    api_key: str
    user_type: str = "user"
    libraries: list[FakeAbsLibrary] = field(default_factory=list)
    items: list[FakeAbsItem] = field(default_factory=list)
    media_progress: list[dict[str, Any]] = field(default_factory=list)


class FakeAbsServer:
    def __init__(
        self,
        base_url: str = "https://abs.example.com",
        *,
        app_name: str = "audiobookshelf",
        server_version: str = "2.20.0",
        is_init: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.app_name = app_name
        self.server_version = server_version
        self.is_init = is_init
        self.connection_error = False
        self.raw_status_body: str | None = None
        self.auth_error_status = 401
        self.text_plain_json = False
        self.omit_inline_stats = False
        self.paginated_authors = False
        self.max_page_size: int | None = None
        self.status_overrides: dict[str, int] = {}
        self.users_by_key: dict[str, FakeAbsUser] = {}
        self.requests: list[FakeAbsRequest] = []

    def add_user(
        self,
        *,
        user_id: str,
        username: str,
        api_key: str,
        libraries: list[FakeAbsLibrary] | None = None,
        user_type: str = "user",
    ) -> FakeAbsUser:
        user = FakeAbsUser(
            user_id=user_id,
            username=username,
            api_key=api_key,
            user_type=user_type,
            libraries=list(libraries) if libraries is not None else [],
        )
        self.users_by_key[api_key] = user
        return user

    def revoke_key(self, api_key: str) -> None:
        self.users_by_key.pop(api_key, None)

    def rotate_key(self, old_key: str, new_key: str) -> FakeAbsUser:
        user = self.users_by_key.pop(old_key)
        user.api_key = new_key
        self.users_by_key[new_key] = user
        return user

    def _json_response(
        self, method: str, url: URL, data: Any, *, status: int = 200
    ) -> AiohttpClientMockResponse:
        if self.text_plain_json:
            return AiohttpClientMockResponse(
                method,
                url,
                status=status,
                text=json.dumps(data),
                headers={"Content-Type": "text/plain"},
            )
        return AiohttpClientMockResponse(method, url, status=status, json=data)

    def _authenticate(self, headers: dict[str, str]) -> FakeAbsUser | None:
        auth_header = headers.get("Authorization") or headers.get("authorization") or ""
        if not auth_header.startswith("Bearer "):
            return None
        token = auth_header.removeprefix("Bearer ").strip()
        return self.users_by_key.get(token)

    def handle(
        self, method: str, url: URL, payload: Any, headers: dict[str, str]
    ) -> AiohttpClientMockResponse:
        self.requests.append(
            FakeAbsRequest(method=method, url=url, payload=payload, headers=dict(headers))
        )

        if self.connection_error:
            raise aiohttp.ClientConnectionError(f"Cannot connect to {url.host}")

        path = url.path.rstrip("/") or "/"

        if path in self.status_overrides:
            return AiohttpClientMockResponse(
                method, url, status=self.status_overrides[path], text="error"
            )

        if method == "GET" and path == "/status":
            if self.raw_status_body is not None:
                return AiohttpClientMockResponse(
                    method,
                    url,
                    status=200,
                    text=self.raw_status_body,
                    headers={"Content-Type": "text/html"},
                )
            return self._json_response(
                method,
                url,
                {
                    "app": self.app_name,
                    "serverVersion": self.server_version,
                    "isInit": self.is_init,
                    "language": "en-us",
                },
            )

        user = self._authenticate(headers)
        if user is None:
            return AiohttpClientMockResponse(
                method, url, status=self.auth_error_status, text="Unauthorized"
            )

        if method == "GET" and path == "/api/me":
            return self._json_response(
                method,
                url,
                {
                    "id": user.user_id,
                    "username": user.username,
                    "type": user.user_type,
                    "mediaProgress": user.media_progress,
                    "permissions": {"accessAllLibraries": True},
                    "librariesAccessible": [lib.id for lib in user.libraries],
                },
            )

        if method == "GET" and path == "/api/me/items-in-progress":
            in_progress_items = sorted(
                (item for item in user.items if item.in_progress),
                key=lambda item: item.progress_last_update,
                reverse=True,
            )
            limit_raw = url.query.get("limit")
            if limit_raw is not None:
                in_progress_items = in_progress_items[: int(limit_raw)]
            payload_items: list[dict[str, Any]] = []
            for item in in_progress_items:
                entry = item.to_minified_json()
                entry["progressLastUpdate"] = item.progress_last_update
                if item.media_type == "podcast" and item.recent_episode_id:
                    episode = next(
                        (ep for ep in item.episodes if ep.id == item.recent_episode_id),
                        None,
                    )
                    if episode is not None:
                        entry["recentEpisode"] = {
                            "id": episode.id,
                            "libraryItemId": item.id,
                            "title": episode.title,
                            "duration": episode.duration,
                            "publishedAt": episode.published_at,
                            "audioFile": {
                                "mimeType": episode.mime_type,
                                "duration": episode.duration,
                            },
                        }
                payload_items.append(entry)
            return self._json_response(method, url, {"libraryItems": payload_items})

        if method == "GET" and path == "/api/libraries":
            include_stats = "stats" in url.query.get("include", "").split(",")
            libraries_payload = []
            for lib in user.libraries:
                entry: dict[str, Any] = {
                    "id": lib.id,
                    "name": lib.name,
                    "mediaType": lib.media_type,
                }
                if include_stats and not self.omit_inline_stats:
                    entry["stats"] = {
                        "totalItems": lib.total_items,
                        "totalSize": lib.total_size,
                        "totalDuration": lib.total_duration,
                        "numAudioFiles": lib.num_audio_files,
                    }
                libraries_payload.append(entry)
            return self._json_response(method, url, {"libraries": libraries_payload})

        if method == "GET" and path.startswith("/api/libraries/") and path.endswith("/stats"):
            parts = path.split("/")
            lib_id = parts[3]
            for lib in user.libraries:
                if lib.id == lib_id:
                    return self._json_response(
                        method,
                        url,
                        {
                            "totalItems": lib.total_items,
                            "totalSize": lib.total_size,
                            "totalDuration": lib.total_duration,
                            "numAudioTracks": lib.num_audio_files,
                        },
                    )
            return AiohttpClientMockResponse(method, url, status=404, text="Not Found")

        if method == "GET" and path.startswith("/api/libraries/") and path.endswith("/items"):
            parts = path.split("/")
            lib_id = parts[3]
            lib = next((entry for entry in user.libraries if entry.id == lib_id), None)
            if lib is None:
                return AiohttpClientMockResponse(method, url, status=404, text="Not Found")

            items = [item for item in user.items if item.library_id == lib_id]
            filter_raw = url.query.get("filter")
            if filter_raw and "." in filter_raw:
                group, encoded_value = filter_raw.split(".", 1)
                decoded = base64.b64decode(urllib.parse.unquote(encoded_value)).decode("utf-8")
                if group == "progress" and decoded == "in-progress":
                    items = [item for item in items if item.in_progress]
                elif group == "series":
                    items = [item for item in items if item.series_id == decoded]
                elif group == "authors":
                    items = [item for item in items if item.author_id == decoded]

            sort_field = url.query.get("sort")
            desc = url.query.get("desc") == "1"
            if sort_field == "media.metadata.title":
                items.sort(
                    key=lambda item: (item.title_ignore_prefix or item.title).casefold(),
                    reverse=desc,
                )

            total = len(items)
            limit = int(url.query.get("limit", "0"))
            if self.max_page_size is not None and (limit == 0 or limit > self.max_page_size):
                limit = self.max_page_size
            page = int(url.query.get("page", "0"))
            if limit > 0:
                start = page * limit
                page_items = items[start : start + limit]
            else:
                page_items = items

            return self._json_response(
                method,
                url,
                {
                    "results": [item.to_minified_json() for item in page_items],
                    "total": total,
                    "limit": limit,
                    "page": page,
                    "mediaType": lib.media_type,
                },
            )

        if method == "GET" and path.startswith("/api/libraries/") and path.endswith("/series"):
            parts = path.split("/")
            lib_id = parts[3]
            lib = next((entry for entry in user.libraries if entry.id == lib_id), None)
            if lib is None:
                return AiohttpClientMockResponse(method, url, status=404, text="Not Found")

            grouped: dict[str, tuple[str, list[FakeAbsItem]]] = {}
            for item in user.items:
                if item.library_id != lib_id or not item.series_id:
                    continue
                if item.series_id not in grouped:
                    grouped[item.series_id] = (item.series_name or item.series_id, [])
                grouped[item.series_id][1].append(item)

            def _seq_sort_key(book: FakeAbsItem) -> tuple[int, float, str]:
                try:
                    return (0, float(book.series_sequence), book.title.casefold())
                except ValueError:
                    return (1, 0.0, book.series_sequence.casefold())

            series_list: list[dict[str, Any]] = []
            for series_id, (series_name, books) in sorted(
                grouped.items(), key=lambda pair: pair[1][0].casefold()
            ):
                ordered_books = sorted(books, key=_seq_sort_key)
                series_list.append(
                    {
                        "id": series_id,
                        "name": series_name,
                        "books": [book.to_minified_json() for book in ordered_books],
                        "totalDuration": sum(book.duration for book in ordered_books),
                    }
                )

            total = len(series_list)
            limit = int(url.query.get("limit", "0"))
            if self.max_page_size is not None and (limit == 0 or limit > self.max_page_size):
                limit = self.max_page_size
            page = int(url.query.get("page", "0"))
            page_series = (
                series_list[page * limit : (page + 1) * limit] if limit > 0 else series_list
            )
            return self._json_response(
                method,
                url,
                {
                    "results": page_series,
                    "total": total,
                    "limit": limit,
                    "page": page,
                },
            )

        if method == "GET" and path.startswith("/api/libraries/") and path.endswith("/authors"):
            parts = path.split("/")
            lib_id = parts[3]
            lib = next((entry for entry in user.libraries if entry.id == lib_id), None)
            if lib is None:
                return AiohttpClientMockResponse(method, url, status=404, text="Not Found")

            counts: dict[str, tuple[str, int]] = {}
            for item in user.items:
                if item.library_id != lib_id or not item.author_id:
                    continue
                name, count = counts.get(item.author_id, (item.author_name or item.author_id, 0))
                counts[item.author_id] = (name, count + 1)

            authors_list = [
                {"id": author_id, "name": name, "numBooks": count}
                for author_id, (name, count) in sorted(
                    counts.items(), key=lambda pair: pair[1][0].casefold()
                )
            ]

            if not self.paginated_authors:
                return self._json_response(method, url, {"authors": authors_list})

            total = len(authors_list)
            limit = int(url.query.get("limit", "0"))
            if self.max_page_size is not None and (limit == 0 or limit > self.max_page_size):
                limit = self.max_page_size
            page = int(url.query.get("page", "0"))
            page_authors = (
                authors_list[page * limit : (page + 1) * limit] if limit > 0 else authors_list
            )
            return self._json_response(
                method,
                url,
                {
                    "results": page_authors,
                    "total": total,
                    "limit": limit,
                    "page": page,
                },
            )

        if method == "GET" and path.startswith("/api/items/"):
            parts = path.split("/")
            if len(parts) == 4:
                item_id = parts[3]
                item = next((entry for entry in user.items if entry.id == item_id), None)
                if item is None:
                    return AiohttpClientMockResponse(method, url, status=404, text="Not Found")
                return self._json_response(method, url, item.to_expanded_json())

        return AiohttpClientMockResponse(method, url, status=404, text="Not Found")


class FakeAbsRouter:
    def __init__(self, default_server: FakeAbsServer) -> None:
        self.default_server = default_server
        self._servers: dict[str, FakeAbsServer] = {}
        self.register(default_server)

    @staticmethod
    def _origin_key(url: URL) -> str:
        return f"{url.scheme}://{(url.host or '').lower()}:{url.port}"

    def register(self, server: FakeAbsServer) -> FakeAbsServer:
        parsed = URL(server.base_url)
        self._servers[self._origin_key(parsed)] = server
        return server

    def handle(
        self, method: str, url: URL, payload: Any, headers: dict[str, str]
    ) -> AiohttpClientMockResponse:
        server = self._servers.get(self._origin_key(url))
        if server is None:
            raise aiohttp.ClientConnectionError(f"Unreachable host: {url.host}")
        return server.handle(method, url, payload, headers)


class FakeAbsMocker(AiohttpClientMocker):
    def __init__(self, router: FakeAbsRouter) -> None:
        super().__init__()
        self._router = router

    async def match_request(
        self,
        method: str,
        url: str | URL,
        *,
        data: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: Any = None,
        **kwargs: Any,
    ) -> AiohttpClientMockResponse:
        payload = json if json is not None else data
        parsed_url = URL(url)
        if params:
            parsed_url = parsed_url.with_query(params)
        normalized_headers = dict(headers) if headers else {}
        self.mock_calls.append((method, parsed_url, payload, normalized_headers))
        return self._router.handle(method.upper(), parsed_url, payload, normalized_headers)
