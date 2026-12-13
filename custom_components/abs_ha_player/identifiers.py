from __future__ import annotations

from .const import DOMAIN

MEDIA_SOURCE_ROOT = f"media-source://{DOMAIN}"
MEDIA_SOURCE_PREFIX = f"{MEDIA_SOURCE_ROOT}/"


def build_identifier(kind: str, entry_id: str, *parts: str | int) -> str:
    return "/".join((kind, entry_id, *(str(part) for part in parts)))


def build_media_source_id(kind: str, entry_id: str, *parts: str | int) -> str:
    return f"{MEDIA_SOURCE_PREFIX}{build_identifier(kind, entry_id, *parts)}"


def is_root_media_source_id(media_content_id: str | None) -> bool:
    return not media_content_id or media_content_id in (MEDIA_SOURCE_ROOT, MEDIA_SOURCE_PREFIX)


def strip_media_source_prefix(media_content_id: str) -> str | None:
    if not media_content_id.startswith(MEDIA_SOURCE_PREFIX):
        return None
    return media_content_id.removeprefix(MEDIA_SOURCE_PREFIX)


def parse_identifier(identifier: str) -> tuple[str, str, tuple[str, ...]] | None:
    if not identifier:
        return None
    parts = identifier.split("/")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        return None
    return parts[0], parts[1], tuple(parts[2:])
