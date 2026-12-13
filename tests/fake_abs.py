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
class FakeAbsUser:
    user_id: str
    username: str
    api_key: str
    user_type: str = "user"
    libraries: list[FakeAbsLibrary] = field(default_factory=list)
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
