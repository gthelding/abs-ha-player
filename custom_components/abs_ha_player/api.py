from __future__ import annotations

import json
from typing import Any

import aiohttp

from .const import normalize_server_url
from .models import AbsLibrary, AbsListenerIdentity, AbsServerStatus

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=15)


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
