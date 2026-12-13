from __future__ import annotations

import json
from typing import Any

import aiohttp

from .const import CLIENT_VERSION, NAME, SUPPORTED_MIME_TYPES, normalize_server_url
from .models import (
    AbsAudioTrack,
    AbsChapter,
    AbsLibrary,
    AbsListenerIdentity,
    AbsPlaybackSessionData,
    AbsProgress,
    AbsServerStatus,
)

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=15)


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

    def stream_url(self, session_id: str, track_index: int) -> str:
        return f"{self._base_url}/public/session/{session_id}/track/{track_index}"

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

        raw_chapters = payload.get("chapters")
        chapters: list[AbsChapter] = []
        if isinstance(raw_chapters, list):
            for idx, raw_chapter in enumerate(raw_chapters):
                if not isinstance(raw_chapter, dict):
                    continue
                chapters.append(
                    AbsChapter(
                        id=int(raw_chapter.get("id") if raw_chapter.get("id") is not None else idx),
                        start=float(raw_chapter.get("start") or 0.0),
                        end=float(raw_chapter.get("end") or 0.0),
                        title=str(raw_chapter.get("title") or f"Chapter {idx + 1}"),
                    )
                )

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
            chapters=tuple(chapters),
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
