from __future__ import annotations

import json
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
    id: int
    start: float
    end: float
    title: str


@dataclass
class FakeAbsEpisode:
    id: str
    title: str
    duration: float
    published_at: int = 1700000000000
    mime_type: str = "audio/mpeg"
    chapters: list[FakeAbsChapter] = field(default_factory=list)


@dataclass
class FakeAbsItem:
    id: str
    library_id: str
    title: str
    media_type: str = "book"
    author: str = "Author Name"
    tracks: list[FakeAbsTrack] = field(default_factory=list)
    chapters: list[FakeAbsChapter] = field(default_factory=list)
    episodes: list[FakeAbsEpisode] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return sum(track.duration for track in self.tracks)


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
class FakeAbsUser:
    user_id: str
    username: str
    api_key: str
    user_type: str = "user"
    libraries: list[FakeAbsLibrary] = field(default_factory=list)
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
        self.status_overrides: dict[str, int] = {}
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
                item = self.items_by_id.get(item_id)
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
                    tracks = list(item.tracks)
                    chapters = list(item.chapters)
                    duration = item.duration
                    display_title = item.title
                    display_author = item.author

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
                                "id": chapter.id,
                                "start": chapter.start,
                                "end": chapter.end,
                                "title": chapter.title,
                            }
                            for chapter in session.chapters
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
