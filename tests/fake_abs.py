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
class FakeAbsTrack:
    index: int
    start_offset: float
    duration: float
    title: str = "track.mp3"
    mime_type: str = "audio/mpeg"
    content_url: str = ""


@dataclass
class FakeAbsChapter:
    title: str
    start: float
    end: float


@dataclass
class FakeAbsEpisode:
    id: str
    title: str
    published_at: int = 1700000000000
    duration: float = 1800.0
    added_at: int | None = None
    mime_type: str = "audio/mpeg"
    chapters: list[FakeAbsChapter] = field(default_factory=list)


@dataclass
class FakeAbsSession:
    id: str
    user_id: str
    library_id: str
    library_item_id: str
    episode_id: str | None
    media_type: str
    display_title: str
    display_author: str
    duration: float
    current_time: float
    tracks: list[FakeAbsTrack]
    chapters: list[FakeAbsChapter]
    device_id: str = ""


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
    tracks: list[FakeAbsTrack] = field(default_factory=list)
    chapters: list[FakeAbsChapter] = field(default_factory=list)
    episodes: list[FakeAbsEpisode] = field(default_factory=list)
    in_progress: bool = False
    progress_last_update: int = 0
    recent_episode_id: str | None = None
    ebook_format: str | None = None

    def effective_tracks(self) -> list[FakeAbsTrack]:
        if self.tracks:
            return list(self.tracks)
        if self.num_audio_files <= 0 or self.duration <= 0:
            return []
        per_track = self.duration / self.num_audio_files
        return [
            FakeAbsTrack(
                index=idx + 1,
                start_offset=idx * per_track,
                duration=per_track,
                title=f"Track {idx + 1}",
                mime_type="audio/mpeg",
            )
            for idx in range(self.num_audio_files)
        ]

    def effective_duration(self) -> float:
        if self.tracks:
            return sum(track.duration for track in self.tracks)
        return self.duration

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
        track_count = len(self.tracks) if self.tracks else self.num_audio_files
        return {
            "id": self.id,
            "libraryId": self.library_id,
            "mediaType": "book",
            "media": {
                "id": f"book-{self.id}",
                "metadata": metadata,
                "coverPath": f"/covers/{self.id}.jpg",
                "numTracks": track_count,
                "numAudioFiles": track_count,
                "numChapters": len(self.chapters),
                "duration": self.effective_duration(),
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

        resolved_tracks = self.effective_tracks()
        audio_files = [
            {
                "index": track.index,
                "duration": track.duration,
                "mimeType": track.mime_type,
            }
            for track in resolved_tracks
        ]
        tracks = [
            {
                "index": track.index,
                "startOffset": track.start_offset,
                "duration": track.duration,
                "title": track.title,
                "mimeType": track.mime_type,
            }
            for track in resolved_tracks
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
                "duration": self.effective_duration(),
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
    progress_entries: dict[tuple[str, str | None], list[dict[str, Any]]] = field(
        default_factory=dict
    )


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
        self.omit_series_books = False
        self.paginated_authors = False
        self.max_page_size: int | None = None
        self.status_overrides: dict[str, int] = {}
        self.cover_content_types: dict[str, str] = {}
        self.users_by_key: dict[str, FakeAbsUser] = {}
        self.items_by_id: dict[str, FakeAbsItem] = {}
        self.open_sessions: dict[str, FakeAbsSession] = {}
        self.sync_calls: list[dict[str, Any]] = []
        self.close_calls: list[dict[str, Any]] = []
        self.patch_progress_calls: list[dict[str, Any]] = []
        self.multi_entry_progress_wrapper: str | None = None
        self._session_counter = 0
        self.requests: list[FakeAbsRequest] = []

    def add_item(self, item: FakeAbsItem) -> FakeAbsItem:
        self.items_by_id[item.id] = item
        return item

    def set_progress(
        self,
        api_key: str,
        item_id: str,
        *,
        current_time: float,
        duration: float,
        episode_id: str | None = None,
        is_finished: bool = False,
        last_update: int = 1700000000000,
        append: bool = False,
    ) -> dict[str, Any]:
        user = self.users_by_key[api_key]
        key = (item_id, episode_id)
        entry = {
            "id": f"mp-{item_id}-{episode_id or 'book'}-{last_update}",
            "libraryItemId": item_id,
            "episodeId": episode_id,
            "duration": duration,
            "progress": (current_time / duration) if duration > 0 else 0.0,
            "currentTime": current_time,
            "isFinished": is_finished,
            "hideFromContinueListening": False,
            "lastUpdate": last_update,
        }
        if append and key in user.progress_entries:
            user.progress_entries[key].append(entry)
        else:
            user.progress_entries[key] = [entry]
        self._refresh_user_media_progress(user)
        return entry

    def get_progress(
        self, api_key: str, item_id: str, episode_id: str | None = None
    ) -> dict[str, Any] | None:
        user = self.users_by_key[api_key]
        entries = user.progress_entries.get((item_id, episode_id))
        if not entries:
            return None
        return max(entries, key=lambda item: int(item.get("lastUpdate") or 0))

    def expire_session(self, session_id: str) -> None:
        self.open_sessions.pop(session_id, None)

    @staticmethod
    def _refresh_user_media_progress(user: FakeAbsUser) -> None:
        user.media_progress = [
            entry for entries in user.progress_entries.values() for entry in entries
        ]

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

        if method == "GET" and path.startswith("/api/items/") and path.endswith("/cover"):
            parts = path.split("/")
            if len(parts) == 5:
                item_id = urllib.parse.unquote(parts[3])
                has_item = item_id in self.items_by_id or any(
                    any(entry.id == item_id for entry in u.items)
                    for u in self.users_by_key.values()
                )
                if has_item:
                    content_type = self.cover_content_types.get(item_id, "image/jpeg")
                    return AiohttpClientMockResponse(
                        method,
                        url,
                        status=200,
                        response=f"COVER:{item_id}".encode(),
                        headers={"Content-Type": content_type},
                    )
            return AiohttpClientMockResponse(method, url, status=404, text="Not Found")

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

        if method == "GET" and path.startswith("/api/me/progress/"):
            parts = path.split("/")
            item_id = parts[4] if len(parts) >= 5 else ""
            episode_id = parts[5] if len(parts) >= 6 else None
            entries = user.progress_entries.get((item_id, episode_id))
            if not entries:
                return AiohttpClientMockResponse(method, url, status=404, text="Not Found")
            if len(entries) > 1:
                if self.multi_entry_progress_wrapper:
                    return self._json_response(
                        method, url, {self.multi_entry_progress_wrapper: list(entries)}
                    )
                return self._json_response(method, url, list(entries))
            return self._json_response(method, url, entries[0])

        if method == "PATCH" and path.startswith("/api/me/progress/"):
            parts = path.split("/")
            item_id = parts[4] if len(parts) >= 5 else ""
            episode_id = parts[5] if len(parts) >= 6 else None
            body = payload if isinstance(payload, dict) else {}
            self.patch_progress_calls.append(
                {
                    "user_id": user.user_id,
                    "item_id": item_id,
                    "episode_id": episode_id,
                    "body": dict(body),
                }
            )
            current_time = float(body.get("currentTime") or 0.0)
            duration = float(body.get("duration") or 0.0)
            is_finished = bool(body.get("isFinished", False))
            self.set_progress(
                user.api_key,
                item_id,
                current_time=current_time,
                duration=duration,
                episode_id=episode_id,
                is_finished=is_finished,
                last_update=1700000000000 + len(self.requests),
            )
            return AiohttpClientMockResponse(
                method, url, status=200, text="OK", headers={"Content-Type": "text/plain"}
            )

        if method == "POST" and path.startswith("/api/items/") and "/play" in path:
            parts = path.split("/")
            if len(parts) >= 5 and parts[4] == "play":
                item_id = parts[3]
                episode_id = parts[5] if len(parts) >= 6 else None
                item = self.items_by_id.get(item_id) or next(
                    (entry for entry in user.items if entry.id == item_id), None
                )
                if item is None:
                    return AiohttpClientMockResponse(method, url, status=404, text="Not Found")

                if episode_id is not None:
                    episode = next((ep for ep in item.episodes if ep.id == episode_id), None)
                    if episode is None:
                        return AiohttpClientMockResponse(method, url, status=404, text="Not Found")
                    tracks = [
                        FakeAbsTrack(
                            index=1,
                            start_offset=0.0,
                            duration=episode.duration,
                            title=episode.title,
                            mime_type=episode.mime_type,
                            content_url=f"/api/items/{item.id}/file/{episode.id}",
                        )
                    ]
                    chapters = list(episode.chapters)
                    duration = episode.duration
                    display_title = episode.title
                    display_author = item.title
                else:
                    tracks = item.effective_tracks()
                    chapters = list(item.chapters)
                    duration = item.effective_duration()
                    display_title = item.title
                    display_author = item.author_name

                existing_progress = self.get_progress(user.api_key, item_id, episode_id)
                current_time = float(existing_progress["currentTime"]) if existing_progress else 0.0
                device_id = ""
                if isinstance(payload, dict):
                    device_info = payload.get("deviceInfo")
                    if isinstance(device_info, dict):
                        device_id = str(device_info.get("deviceId") or "")

                self._session_counter += 1
                session_id = f"sess-{self._session_counter}"
                session = FakeAbsSession(
                    id=session_id,
                    user_id=user.user_id,
                    library_id=item.library_id,
                    library_item_id=item.id,
                    episode_id=episode_id,
                    media_type=item.media_type,
                    display_title=display_title,
                    display_author=display_author,
                    duration=duration,
                    current_time=current_time,
                    tracks=tracks,
                    chapters=chapters,
                    device_id=device_id,
                )
                self.open_sessions[session_id] = session
                return self._json_response(
                    method,
                    url,
                    {
                        "id": session.id,
                        "userId": session.user_id,
                        "libraryId": session.library_id,
                        "libraryItemId": session.library_item_id,
                        "episodeId": session.episode_id,
                        "mediaType": session.media_type,
                        "mediaMetadata": {
                            "title": session.display_title,
                            "authorName": session.display_author,
                        },
                        "displayTitle": session.display_title,
                        "displayAuthor": session.display_author,
                        "duration": session.duration,
                        "playMethod": 0,
                        "currentTime": session.current_time,
                        "chapters": [
                            {
                                "id": idx,
                                "start": chapter.start,
                                "end": chapter.end,
                                "title": chapter.title,
                            }
                            for idx, chapter in enumerate(session.chapters)
                        ],
                        "audioTracks": [
                            {
                                "index": track.index,
                                "startOffset": track.start_offset,
                                "duration": track.duration,
                                "title": track.title,
                                "contentUrl": track.content_url
                                or f"/api/items/{item.id}/file/{track.index}",
                                "mimeType": track.mime_type,
                            }
                            for track in session.tracks
                        ],
                    },
                )

        if method == "POST" and path.startswith("/api/session/") and path.endswith("/sync"):
            parts = path.split("/")
            session_id = parts[3]
            session = self.open_sessions.get(session_id)
            if session is None or session.user_id != user.user_id:
                return AiohttpClientMockResponse(method, url, status=404, text="Not Found")
            body = payload if isinstance(payload, dict) else {}
            self.sync_calls.append(
                {
                    "session_id": session_id,
                    "user_id": user.user_id,
                    "item_id": session.library_item_id,
                    "episode_id": session.episode_id,
                    "body": dict(body),
                }
            )
            current_time = float(body.get("currentTime") or 0.0)
            duration = float(body.get("duration") or session.duration)
            session.current_time = current_time
            self.set_progress(
                user.api_key,
                session.library_item_id,
                current_time=current_time,
                duration=duration,
                episode_id=session.episode_id,
                last_update=1700000000000 + len(self.requests),
            )
            return AiohttpClientMockResponse(
                method, url, status=200, text="OK", headers={"Content-Type": "text/plain"}
            )

        if method == "POST" and path.startswith("/api/session/") and path.endswith("/close"):
            parts = path.split("/")
            session_id = parts[3]
            session = self.open_sessions.get(session_id)
            if session is None or session.user_id != user.user_id:
                return AiohttpClientMockResponse(method, url, status=404, text="Not Found")
            del self.open_sessions[session_id]
            body = payload if isinstance(payload, dict) else {}
            self.close_calls.append(
                {
                    "session_id": session_id,
                    "user_id": user.user_id,
                    "item_id": session.library_item_id,
                    "episode_id": session.episode_id,
                    "body": dict(body),
                }
            )
            if body and "currentTime" in body:
                current_time = float(body["currentTime"])
                duration = float(body.get("duration") or session.duration)
                self.set_progress(
                    user.api_key,
                    session.library_item_id,
                    current_time=current_time,
                    duration=duration,
                    episode_id=session.episode_id,
                    last_update=1700000000000 + len(self.requests),
                )
            return AiohttpClientMockResponse(
                method, url, status=200, text="OK", headers={"Content-Type": "text/plain"}
            )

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
                series_entry: dict[str, Any] = {
                    "id": series_id,
                    "name": series_name,
                    "totalDuration": sum(book.duration for book in ordered_books),
                }
                if not self.omit_series_books:
                    series_entry["books"] = [book.to_minified_json() for book in ordered_books]
                series_list.append(series_entry)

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
