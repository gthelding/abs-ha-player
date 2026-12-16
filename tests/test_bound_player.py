from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.media_player import (
    ATTR_MEDIA_ALBUM_NAME,
    ATTR_MEDIA_ARTIST,
    ATTR_MEDIA_CONTENT_ID,
    ATTR_MEDIA_CONTENT_TYPE,
    ATTR_MEDIA_DURATION,
    ATTR_MEDIA_EPISODE,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_POSITION_UPDATED_AT,
    ATTR_MEDIA_SEEK_POSITION,
    ATTR_MEDIA_SERIES_TITLE,
    ATTR_MEDIA_TITLE,
    ATTR_MEDIA_VOLUME_LEVEL,
    ATTR_MEDIA_VOLUME_MUTED,
    DATA_COMPONENT,
    BrowseError,
    MediaPlayerState,
)
from homeassistant.const import ATTR_ENTITY_PICTURE, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.abs_ha_player.const import (
    CONF_API_KEY,
    CONF_BOUND_SPEAKERS,
    CONF_ENABLED_LIBRARIES,
    CONF_SERVER_URL,
    CONF_USER_ID,
    CONF_USERNAME,
    DOMAIN,
    build_unique_id,
)
from custom_components.abs_ha_player.playback import get_playback_coordinator
from tests.conftest import DEFAULT_SERVER_URL, GREG_API_KEY, SARAH_API_KEY
from tests.fake_abs import FakeAbsChapter, FakeAbsEpisode, FakeAbsItem, FakeAbsRouter, FakeAbsTrack
from tests.fake_speaker import FakeSpeakerHub


def _extract_select_option_values(data_schema, field_name: str) -> list[str]:
    for key, validator in data_schema.schema.items():
        if key.schema == field_name:
            options = validator.config["options"]
            return [opt["value"] if isinstance(opt, dict) else opt for opt in options]
    raise AssertionError(f"Field {field_name!r} not found in schema")


async def _setup_entry(
    hass: HomeAssistant,
    *,
    entry_id: str = "entry-greg",
    api_key: str = GREG_API_KEY,
    user_id: str = "usr-greg",
    username: str = "greg",
    enabled_libraries: list[str] | None = None,
    bound_speakers: list[str] | None = None,
) -> MockConfigEntry:
    hass.config.media_dirs = {}
    assert await async_setup_component(hass, "media_source", {})
    libraries = (
        enabled_libraries
        if enabled_libraries is not None
        else [
            "lib-audiobooks",
            "lib-podcasts",
        ]
    )
    speakers = bound_speakers if bound_speakers is not None else []
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        unique_id=build_unique_id(DEFAULT_SERVER_URL, user_id),
        title=f"{username} (abs.example.com)",
        data={
            CONF_SERVER_URL: DEFAULT_SERVER_URL,
            CONF_API_KEY: api_key,
            CONF_USER_ID: user_id,
            CONF_USERNAME: username,
            CONF_ENABLED_LIBRARIES: libraries,
            CONF_BOUND_SPEAKERS: speakers,
        },
        options={
            CONF_ENABLED_LIBRARIES: libraries,
            CONF_BOUND_SPEAKERS: speakers,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _bound_player_entity_ids(hass: HomeAssistant, entry_id: str) -> list[str]:
    registry = er.async_get(hass)
    return sorted(
        reg_entry.entity_id
        for reg_entry in er.async_entries_for_config_entry(registry, entry_id)
        if reg_entry.domain == "media_player"
    )


async def test_bound_player_entities_created_and_updated_via_options_flow(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    hub = FakeSpeakerHub(hass)
    await hub.async_add_speaker("media_player.living_room_cast", friendly_name="Living Room Cast")
    await hub.async_add_speaker("media_player.bedroom_sonos", friendly_name="Bedroom Sonos")

    entry = await _setup_entry(
        hass,
        bound_speakers=["media_player.living_room_cast"],
    )

    entities = _bound_player_entity_ids(hass, entry.entry_id)
    assert len(entities) == 1
    living_bound_id = entities[0]
    living_state = hass.states.get(living_bound_id)
    assert living_state is not None
    assert living_state.state == MediaPlayerState.IDLE

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.FORM
    offered_speakers = _extract_select_option_values(flow["data_schema"], CONF_BOUND_SPEAKERS)
    assert living_bound_id not in offered_speakers
    assert offered_speakers == [
        "media_player.bedroom_sonos",
        "media_player.living_room_cast",
    ]

    result = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={
            CONF_ENABLED_LIBRARIES: ["lib-audiobooks", "lib-podcasts"],
            CONF_BOUND_SPEAKERS: [
                "media_player.living_room_cast",
                "media_player.bedroom_sonos",
            ],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    entities = _bound_player_entity_ids(hass, entry.entry_id)
    assert len(entities) == 2

    flow2 = await hass.config_entries.options.async_init(entry.entry_id)
    result2 = await hass.config_entries.options.async_configure(
        flow2["flow_id"],
        user_input={
            CONF_ENABLED_LIBRARIES: ["lib-audiobooks", "lib-podcasts"],
            CONF_BOUND_SPEAKERS: ["media_player.bedroom_sonos"],
        },
    )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    remaining = _bound_player_entity_ids(hass, entry.entry_id)
    assert len(remaining) == 1
    assert living_bound_id not in remaining
    assert hass.states.get(living_bound_id) is None
    assert er.async_get(hass).async_get(living_bound_id) is None


def _seed_library_items(fake_abs_router: FakeAbsRouter) -> None:
    server = fake_abs_router.default_server
    greg = server.users_by_key[GREG_API_KEY]
    sarah = server.users_by_key[SARAH_API_KEY]

    dune = FakeAbsItem(
        id="book-dune",
        library_id="lib-audiobooks",
        title="Dune",
        author_name="Frank Herbert",
        media_type="book",
        duration=3600.0,
        num_audio_files=3,
        tracks=[
            FakeAbsTrack(
                index=1,
                start_offset=0.0,
                duration=1200.0,
                title="01.mp3",
                mime_type="audio/mpeg",
            ),
            FakeAbsTrack(
                index=2,
                start_offset=1200.0,
                duration=1200.0,
                title="02.m4b",
                mime_type="audio/mp4",
            ),
            FakeAbsTrack(
                index=3,
                start_offset=2400.0,
                duration=1200.0,
                title="03.mp3",
                mime_type="audio/mpeg",
            ),
        ],
        chapters=[
            FakeAbsChapter(title="Chapter 1", start=0.0, end=600.0),
            FakeAbsChapter(title="Chapter 2", start=600.0, end=1500.0),
            FakeAbsChapter(title="Chapter 3", start=1500.0, end=3600.0),
        ],
    )
    short_story = FakeAbsItem(
        id="book-no-chapters",
        library_id="lib-audiobooks",
        title="Short Story",
        author_name="Ursula K. Le Guin",
        media_type="book",
        duration=100.0,
        num_audio_files=1,
        tracks=[
            FakeAbsTrack(
                index=1,
                start_offset=0.0,
                duration=100.0,
                title="story.mp3",
                mime_type="audio/mpeg",
            ),
        ],
        chapters=[],
    )
    podcast = FakeAbsItem(
        id="pod-history",
        library_id="lib-podcasts",
        title="Revolutions",
        author_name="Mike Duncan",
        media_type="podcast",
        episodes=[
            FakeAbsEpisode(
                id="ep-101",
                title="Episode 1",
                duration=1800.0,
                mime_type="audio/mpeg",
                published_at=1700000100000,
            ),
        ],
    )
    foundation = FakeAbsItem(
        id="book-sarah",
        library_id="lib-sarah-books",
        title="Foundation",
        author_name="Isaac Asimov",
        media_type="book",
        duration=900.0,
        num_audio_files=1,
        tracks=[
            FakeAbsTrack(
                index=1,
                start_offset=0.0,
                duration=900.0,
                title="01.mp3",
                mime_type="audio/mpeg",
            ),
        ],
    )
    for item in (dune, short_story, podcast):
        server.add_item(item)
        greg.items.append(item)
    server.add_item(foundation)
    sarah.items.append(foundation)


async def test_bound_player_browse_opens_directly_at_listener_root_and_navigates(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    hub = FakeSpeakerHub(hass)
    await hub.async_add_speaker("media_player.living_room_cast", friendly_name="Living Room Cast")

    greg_entry = await _setup_entry(
        hass,
        entry_id="entry-greg",
        api_key=GREG_API_KEY,
        user_id="usr-greg",
        username="greg",
        enabled_libraries=["lib-audiobooks"],
        bound_speakers=["media_player.living_room_cast"],
    )
    sarah_entry = await _setup_entry(
        hass,
        entry_id="entry-sarah",
        api_key=SARAH_API_KEY,
        user_id="usr-sarah",
        username="sarah",
        enabled_libraries=["lib-sarah-books"],
        bound_speakers=["media_player.living_room_cast"],
    )

    greg_bound_id = _bound_player_entity_ids(hass, greg_entry.entry_id)[0]
    sarah_bound_id = _bound_player_entity_ids(hass, sarah_entry.entry_id)[0]

    greg_entity = hass.data[DATA_COMPONENT].get_entity(greg_bound_id)
    assert greg_entity is not None

    root = await greg_entity.async_browse_media()
    assert root.media_content_id == f"media-source://{DOMAIN}/listener/{greg_entry.entry_id}"
    assert [child.title for child in root.children] == ["Continue Listening", "Audiobooks"]

    service_root = await hass.services.async_call(
        "media_player",
        "browse_media",
        {"entity_id": greg_bound_id},
        blocking=True,
        return_response=True,
    )
    assert [child.title for child in service_root[greg_bound_id].children] == [
        "Continue Listening",
        "Audiobooks",
    ]

    library_node = await greg_entity.async_browse_media(
        root.children[1].media_content_type,
        root.children[1].media_content_id,
    )
    assert [child.title for child in library_node.children] == [
        "In Progress",
        "Series",
        "Authors",
        "All Books",
    ]

    book_node = await greg_entity.async_browse_media(
        "album",
        f"media-source://{DOMAIN}/item/{greg_entry.entry_id}/book-dune",
    )
    assert book_node.title == "Dune"
    assert len(book_node.children) == 3

    sarah_entity = hass.data[DATA_COMPONENT].get_entity(sarah_bound_id)
    sarah_root = await sarah_entity.async_browse_media()
    assert [child.title for child in sarah_root.children] == [
        "Continue Listening",
        "Sarah's Audiobooks",
    ]

    with pytest.raises(BrowseError):
        await greg_entity.async_browse_media(
            "album",
            f"media-source://{DOMAIN}/item/{sarah_entry.entry_id}/book-sarah",
        )

    with pytest.raises(BrowseError):
        await greg_entity.async_browse_media("music", "media-source://local/song.mp3")


async def test_bound_player_play_media_mirrors_whole_book_metadata_cover_pause_stop(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1600.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
    )
    entry = await _setup_entry(
        hass,
        bound_speakers=[living_room.entity_id],
    )
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert len(living_room.play_media_calls) == 1
    assert living_room.play_media_calls[0]["media_content_id"].endswith("/track/2")
    assert living_room.seek_calls == [pytest.approx(400.0)]

    state = hass.states.get(bound_id)
    assert state is not None
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes[ATTR_MEDIA_TITLE] == "Dune"
    assert state.attributes[ATTR_MEDIA_ARTIST] == "Frank Herbert"
    assert state.attributes[ATTR_MEDIA_ALBUM_NAME] == "Chapter 3"
    assert state.attributes[ATTR_MEDIA_DURATION] == pytest.approx(3600.0)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(1600.0)
    assert state.attributes[ATTR_MEDIA_POSITION_UPDATED_AT] is not None

    entity_picture = state.attributes[ATTR_ENTITY_PICTURE]
    assert entity_picture.startswith(f"/api/media_player_proxy/{bound_id}?")
    bound_entity = hass.data[DATA_COMPONENT].get_entity(bound_id)
    assert bound_entity.media_image_remotely_accessible is False
    image_bytes, content_type = await bound_entity.async_get_media_image()
    assert image_bytes == b"COVER:book-dune"
    assert content_type == "image/jpeg"

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(1620.0)

    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert living_room.pause_calls == 1
    state = hass.states.get(bound_id)
    assert state.state == MediaPlayerState.PAUSED
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(1620.0)

    await hass.services.async_call(
        "media_player",
        "media_stop",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert living_room.stop_calls == 1
    state = hass.states.get(bound_id)
    assert state.state == MediaPlayerState.IDLE
    assert ATTR_MEDIA_TITLE not in state.attributes
    assert ATTR_ENTITY_PICTURE not in state.attributes
    assert server.open_sessions == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1620.0)


async def test_bound_player_podcast_metadata_and_external_takeover_returns_to_idle(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=120.0,
        duration=1800.0,
    )

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1800.0,
    )
    entry = await _setup_entry(
        hass,
        bound_speakers=[living_room.entity_id],
    )
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: (
                f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-history/ep-101"
            ),
            ATTR_MEDIA_CONTENT_TYPE: "episode",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(bound_id)
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes[ATTR_MEDIA_TITLE] == "Episode 1"
    assert state.attributes[ATTR_MEDIA_ARTIST] == "Revolutions"
    assert state.attributes[ATTR_MEDIA_SERIES_TITLE] == "Revolutions"
    assert state.attributes[ATTR_MEDIA_EPISODE] == "Episode 1"
    assert state.attributes[ATTR_MEDIA_DURATION] == pytest.approx(1800.0)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(120.0)

    freezer.tick(timedelta(seconds=15))
    living_room.take_over("spotify:track:12345")
    await hass.async_block_till_done()

    state = hass.states.get(bound_id)
    assert state.state == MediaPlayerState.IDLE
    assert ATTR_MEDIA_TITLE not in state.attributes
    assert server.open_sessions == {}
    assert server.get_progress(GREG_API_KEY, "pod-history", "ep-101")[
        "currentTime"
    ] == pytest.approx(135.0)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": bound_id,
                ATTR_MEDIA_CONTENT_ID: "https://example.com/other.mp3",
                ATTR_MEDIA_CONTENT_TYPE: "audio/mpeg",
            },
            blocking=True,
        )


async def test_idle_bound_player_media_play_starts_most_recent_continue_listening_book(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.items_by_id["book-dune"].in_progress = True
    server.items_by_id["book-dune"].progress_last_update = 1700000200000
    server.items_by_id["pod-history"].in_progress = True
    server.items_by_id["pod-history"].recent_episode_id = "ep-101"
    server.items_by_id["pod-history"].progress_last_update = 1700000300000
    server.set_progress(GREG_API_KEY, "book-dune", current_time=450.0, duration=3600.0)
    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=300.0,
        duration=1800.0,
    )

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
    )
    entry = await _setup_entry(
        hass,
        enabled_libraries=["lib-audiobooks"],
        bound_speakers=[living_room.entity_id],
    )
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(bound_id)
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes[ATTR_MEDIA_TITLE] == "Dune"
    assert living_room.seek_calls == [pytest.approx(450.0)]


async def test_idle_bound_player_media_play_starts_most_recent_podcast_and_handles_empty(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1800.0,
    )
    entry = await _setup_entry(
        hass,
        enabled_libraries=["lib-audiobooks", "lib-podcasts"],
        bound_speakers=[living_room.entity_id],
    )
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "media_player",
            "media_play",
            {"entity_id": bound_id},
            blocking=True,
        )

    server.items_by_id["book-dune"].in_progress = True
    server.items_by_id["book-dune"].progress_last_update = 1700000100000
    server.items_by_id["pod-history"].in_progress = True
    server.items_by_id["pod-history"].recent_episode_id = "ep-101"
    server.items_by_id["pod-history"].progress_last_update = 1700000500000
    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=240.0,
        duration=1800.0,
    )

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(bound_id)
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes[ATTR_MEDIA_TITLE] == "Episode 1"
    assert state.attributes[ATTR_MEDIA_SERIES_TITLE] == "Revolutions"
    assert living_room.seek_calls == [pytest.approx(240.0)]


async def test_paused_bound_player_resume_within_tolerance_unpauses_in_place(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=300.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
    )
    entry = await _setup_entry(hass, bound_speakers=[living_room.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=304.0,
        duration=3600.0,
        last_update=1700000900000,
    )
    living_room.service_log.clear()
    living_room.seek_calls.clear()
    progress_requests_before = sum(
        1 for req in server.requests if req.method == "GET" and "/api/me/progress/" in req.url.path
    )

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    progress_requests_after = sum(
        1 for req in server.requests if req.method == "GET" and "/api/me/progress/" in req.url.path
    )
    assert progress_requests_after - progress_requests_before == 1
    assert living_room.seek_calls == []
    assert living_room.service_log == [("media_play", None, MediaPlayerState.PAUSED)]
    assert hass.states.get(bound_id).state == MediaPlayerState.PLAYING


async def test_paused_bound_player_resume_beyond_tolerance_seeks_before_play_zero_blip(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=300.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
    )
    entry = await _setup_entry(hass, bound_speakers=[living_room.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    server.status_overrides["/api/me/progress/book-dune"] = 500
    living_room.service_log.clear()
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "media_player",
            "media_play",
            {"entity_id": bound_id},
            blocking=True,
        )
    assert living_room.service_log == []
    server.status_overrides.pop("/api/me/progress/book-dune")

    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=850.0,
        duration=3600.0,
        last_update=1700000900000,
    )
    living_room.service_log.clear()
    sync_count_before = len(server.sync_calls)

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert living_room.service_log == [
        ("media_seek", pytest.approx(850.0), MediaPlayerState.PAUSED),
        ("media_play", None, MediaPlayerState.PAUSED),
    ]
    assert len(server.sync_calls) == sync_count_before
    state = hass.states.get(bound_id)
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(850.0)


async def test_paused_bound_player_resume_switches_track_without_playing_stale_track(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=300.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
    )
    entry = await _setup_entry(hass, bound_speakers=[living_room.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=1700.0,
        duration=3600.0,
        last_update=1700000900000,
    )
    living_room.service_log.clear()

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert [action for action, _, _ in living_room.service_log] == ["play_media", "media_seek"]
    assert living_room.service_log[0][1].endswith("/track/2")
    assert living_room.service_log[1][1] == pytest.approx(500.0)
    state = hass.states.get(bound_id)
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(1700.0)
    assert state.attributes[ATTR_MEDIA_ALBUM_NAME] == "Chapter 3"


async def test_bound_player_whole_book_seek_within_and_across_tracks(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
    )
    entry = await _setup_entry(hass, bound_speakers=[living_room.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    living_room.service_log.clear()
    await hass.services.async_call(
        "media_player",
        "media_seek",
        {"entity_id": bound_id, ATTR_MEDIA_SEEK_POSITION: 750.0},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert living_room.service_log == [
        ("media_seek", pytest.approx(750.0), MediaPlayerState.PLAYING)
    ]
    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(750.0)
    assert state.attributes[ATTR_MEDIA_ALBUM_NAME] == "Chapter 2"

    living_room.service_log.clear()
    await hass.services.async_call(
        "media_player",
        "media_seek",
        {"entity_id": bound_id, ATTR_MEDIA_SEEK_POSITION: 2650.0},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert [action for action, _, _ in living_room.service_log] == ["play_media", "media_seek"]
    assert living_room.service_log[0][1].endswith("/track/3")
    assert living_room.service_log[1][1] == pytest.approx(250.0)
    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(2650.0)
    assert state.attributes[ATTR_MEDIA_ALBUM_NAME] == "Chapter 3"


async def test_bound_player_next_and_previous_track_navigate_chapters(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=200.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
    )
    entry = await _setup_entry(hass, bound_speakers=[living_room.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_next_track",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(600.0)
    assert state.attributes[ATTR_MEDIA_ALBUM_NAME] == "Chapter 2"

    await hass.services.async_call(
        "media_player",
        "media_next_track",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(1500.0)
    assert state.attributes[ATTR_MEDIA_ALBUM_NAME] == "Chapter 3"
    assert living_room.media_content_id.endswith("/track/2")

    living_room.service_log.clear()
    await hass.services.async_call(
        "media_player",
        "media_next_track",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert living_room.service_log == []

    await hass.services.async_call(
        "media_player",
        "media_previous_track",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(600.0)
    assert state.attributes[ATTR_MEDIA_ALBUM_NAME] == "Chapter 2"
    assert living_room.media_content_id.endswith("/track/1")

    await hass.services.async_call(
        "media_player",
        "media_previous_track",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(0.0)
    assert state.attributes[ATTR_MEDIA_ALBUM_NAME] == "Chapter 1"


async def test_bound_player_next_and_previous_track_fallback_30s_clamped_without_chapters(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-no-chapters", current_time=80.0, duration=100.0)

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=100.0,
    )
    entry = await _setup_entry(hass, bound_speakers=[living_room.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: (
                f"media-source://{DOMAIN}/item/{entry.entry_id}/book-no-chapters"
            ),
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_next_track",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_POSITION] == pytest.approx(100.0)

    await hass.services.async_call(
        "media_player",
        "media_previous_track",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_POSITION] == pytest.approx(70.0)

    await hass.services.async_call(
        "media_player",
        "media_seek",
        {"entity_id": bound_id, ATTR_MEDIA_SEEK_POSITION: 15.0},
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_previous_track",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_POSITION] == pytest.approx(0.0)


async def test_bound_player_mirrors_and_forwards_volume_and_mute(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        volume_level=0.4,
        is_volume_muted=False,
    )
    entry = await _setup_entry(hass, bound_speakers=[living_room.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_VOLUME_LEVEL] == pytest.approx(0.4)
    assert state.attributes[ATTR_MEDIA_VOLUME_MUTED] is False

    await hass.services.async_call(
        "media_player",
        "volume_set",
        {"entity_id": bound_id, ATTR_MEDIA_VOLUME_LEVEL: 0.65},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert living_room.volume_set_calls == [pytest.approx(0.65)]
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_VOLUME_LEVEL] == pytest.approx(0.65)

    await hass.services.async_call(
        "media_player",
        "volume_up",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert living_room.volume_up_calls == 1
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_VOLUME_LEVEL] == pytest.approx(0.75)

    await hass.services.async_call(
        "media_player",
        "volume_down",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert living_room.volume_down_calls == 1
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_VOLUME_LEVEL] == pytest.approx(0.65)

    await hass.services.async_call(
        "media_player",
        "volume_mute",
        {"entity_id": bound_id, ATTR_MEDIA_VOLUME_MUTED: True},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert living_room.volume_mute_calls == [True]
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_VOLUME_MUTED] is True

    living_room.volume_level = 0.25
    living_room.is_volume_muted = False
    living_room.write_state()
    await hass.async_block_till_done()
    state = hass.states.get(bound_id)
    assert state.attributes[ATTR_MEDIA_VOLUME_LEVEL] == pytest.approx(0.25)
    assert state.attributes[ATTR_MEDIA_VOLUME_MUTED] is False


async def test_room_to_room_handoff_between_two_bound_players(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.items_by_id["book-dune"].in_progress = True
    server.items_by_id["book-dune"].progress_last_update = 1700000200000
    server.set_progress(GREG_API_KEY, "book-dune", current_time=500.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    living_room = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
    )
    bedroom = await hub.async_add_speaker(
        "media_player.bedroom_sonos",
        friendly_name="Bedroom Sonos",
        track_duration=1200.0,
    )
    entry = await _setup_entry(
        hass,
        bound_speakers=[living_room.entity_id, bedroom.entity_id],
    )
    sarah_entry = await _setup_entry(
        hass,
        entry_id="entry-sarah",
        api_key=SARAH_API_KEY,
        user_id="usr-sarah",
        username="sarah",
        enabled_libraries=["lib-sarah-books"],
        bound_speakers=[living_room.entity_id],
    )

    greg_entities = _bound_player_entity_ids(hass, entry.entry_id)
    bedroom_bound = next(eid for eid in greg_entities if "bedroom" in eid)
    living_bound = next(eid for eid in greg_entities if "living_room" in eid)
    sarah_living_bound = _bound_player_entity_ids(hass, sarah_entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_bound,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(living_bound).state == MediaPlayerState.PLAYING
    assert hass.states.get(bedroom_bound).state == MediaPlayerState.IDLE
    assert hass.states.get(sarah_living_bound).state == MediaPlayerState.IDLE

    freezer.tick(timedelta(seconds=35))

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bedroom_bound},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert living_room.stop_calls == 1
    assert hass.states.get(living_bound).state == MediaPlayerState.IDLE
    assert hass.states.get(living_bound).attributes[ATTR_MEDIA_TITLE] == "Dune"
    assert ATTR_MEDIA_POSITION not in hass.states.get(living_bound).attributes

    bedroom_state = hass.states.get(bedroom_bound)
    assert bedroom_state.state == MediaPlayerState.PLAYING
    assert bedroom_state.attributes[ATTR_MEDIA_TITLE] == "Dune"
    assert bedroom_state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(535.0)
    assert bedroom.seek_calls == [pytest.approx(535.0)]
    assert len(server.open_sessions) == 1


async def test_paused_bound_player_resume_chromecast_late_seek(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=300.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    cast = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        track_duration=1200.0,
        chromecast_late_seek=True,
    )
    entry = await _setup_entry(hass, bound_speakers=[cast.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=720.0,
        duration=3600.0,
        last_update=1700000900000,
    )
    cast.service_log.clear()

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert [action for action, _, _ in cast.service_log] == ["media_play", "media_seek"]
    assert cast.service_log[1][1] == pytest.approx(720.0)
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_POSITION] == pytest.approx(720.0)


async def test_play_media_sends_enqueue_replace_when_speaker_supports_enqueue(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    hub = FakeSpeakerHub(hass)
    ma_speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        supports_enqueue=True,
    )
    plain_speaker = await hub.async_add_speaker(
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        supports_enqueue=False,
    )
    entry = await _setup_entry(hass, bound_speakers=[ma_speaker.entity_id, plain_speaker.entity_id])
    bound_ids = {
        hass.states.get(eid).attributes["friendly_name"]: eid
        for eid in _bound_player_entity_ids(hass, entry.entry_id)
    }
    ma_bound = bound_ids["Study Show 8 (ABS - greg)"]
    plain_bound = bound_ids["Living Room Cast (ABS - greg)"]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": ma_bound,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert ma_speaker.play_media_calls[-1].get("enqueue") == "replace"

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": plain_bound,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert "enqueue" not in plain_speaker.play_media_calls[-1]


async def test_failed_earlier_play_media_does_not_close_newer_session(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
    )
    entry = await _setup_entry(hass, bound_speakers=[speaker.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    original_handle = speaker.handle_play_media
    first_call = True

    async def _overlapping_play_media(
        media_content_id: str,
        media_content_type: str,
        *,
        enqueue: Any = None,
    ) -> None:
        nonlocal first_call
        if first_call:
            first_call = False
            await hass.services.async_call(
                "media_player",
                "play_media",
                {
                    "entity_id": bound_id,
                    ATTR_MEDIA_CONTENT_ID: (
                        f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune"
                    ),
                    ATTR_MEDIA_CONTENT_TYPE: "album",
                },
                blocking=True,
            )
            raise HomeAssistantError("First request superseded and 404d")
        await original_handle(media_content_id, media_content_type, enqueue=enqueue)

    speaker.handle_play_media = _overlapping_play_media  # type: ignore[method-assign]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": bound_id,
                ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
                ATTR_MEDIA_CONTENT_TYPE: "album",
            },
            blocking=True,
        )
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    active = coordinator.get_session_for_speaker(speaker.entity_id)
    assert active is not None
    assert active.session_id in server.open_sessions
    assert hass.states.get(bound_id).state == MediaPlayerState.PLAYING


async def test_sendspin_pause_dropping_to_idle_keeps_bound_player_paused_with_metadata(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=300.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    sendspin = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        idle_on_pause=True,
        supports_enqueue=True,
    )
    entry = await _setup_entry(hass, bound_speakers=[sendspin.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=30))
    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(sendspin.entity_id).state == MediaPlayerState.IDLE
    paused_state = hass.states.get(bound_id)
    assert paused_state is not None
    assert paused_state.state == MediaPlayerState.PAUSED
    assert paused_state.attributes[ATTR_MEDIA_TITLE] == "Dune"
    assert paused_state.attributes[ATTR_MEDIA_ARTIST] == "Frank Herbert"
    assert paused_state.attributes[ATTR_ENTITY_PICTURE].startswith("/api/media_player_proxy/")
    assert paused_state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(330.0)
    assert server.close_calls == []
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(330.0)

    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=700.0,
        duration=3600.0,
        last_update=1700000900000,
    )
    play_count_before = len(sendspin.play_media_calls)

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert len(sendspin.play_media_calls) == play_count_before + 1
    assert sendspin.seek_calls[-1] == pytest.approx(700.0)
    resumed_state = hass.states.get(bound_id)
    assert resumed_state.state == MediaPlayerState.PLAYING
    assert resumed_state.attributes[ATTR_MEDIA_TITLE] == "Dune"
    assert resumed_state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(700.0)

    await hass.services.async_call(
        "media_player",
        "media_stop",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(bound_id).state == MediaPlayerState.IDLE
    assert server.open_sessions == {}


async def test_sendspin_pause_to_idle_prefers_old_state_position_over_zeroed_idle_state(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=400.0, duration=3600.0)

    hub = FakeSpeakerHub(hass)
    sendspin = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        idle_on_pause=True,
        zero_position_on_stop=True,
    )
    entry = await _setup_entry(hass, bound_speakers=[sendspin.entity_id])
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=20))
    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(420.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(420.0)
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_POSITION] == pytest.approx(420.0)


async def test_idle_bound_player_shows_continue_listening_preview_metadata(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.items_by_id["book-dune"].in_progress = True
    server.items_by_id["book-dune"].progress_last_update = 1700000100000
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=450.0,
        duration=3600.0,
        last_update=1700000100000,
    )

    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
    )
    entry = await _setup_entry(hass, bound_speakers=[speaker.entity_id])
    await hass.async_block_till_done()
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    state = hass.states.get(bound_id)
    assert state is not None
    assert state.state == MediaPlayerState.IDLE
    assert state.attributes[ATTR_MEDIA_TITLE] == "Dune"
    assert state.attributes[ATTR_MEDIA_ARTIST] == "Frank Herbert"
    assert state.attributes[ATTR_MEDIA_DURATION] == pytest.approx(3600.0)
    assert state.attributes[ATTR_ENTITY_PICTURE].startswith("/api/media_player_proxy/")


async def test_idle_bound_player_shows_podcast_preview_and_clears_when_empty(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
    )
    entry = await _setup_entry(hass, bound_speakers=[speaker.entity_id])
    await hass.async_block_till_done()
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    empty_state = hass.states.get(bound_id)
    assert empty_state is not None
    assert empty_state.state == MediaPlayerState.IDLE
    assert ATTR_MEDIA_TITLE not in empty_state.attributes
    assert ATTR_ENTITY_PICTURE not in empty_state.attributes

    server = fake_abs_router.default_server
    server.items_by_id["pod-history"].in_progress = True
    server.items_by_id["pod-history"].recent_episode_id = "ep-101"
    server.items_by_id["pod-history"].progress_last_update = 1700000200000
    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=240.0,
        duration=1800.0,
        last_update=1700000200000,
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    podcast_state = hass.states.get(bound_id)
    assert podcast_state is not None
    assert podcast_state.state == MediaPlayerState.IDLE
    assert podcast_state.attributes[ATTR_MEDIA_TITLE] == "Episode 1"
    assert podcast_state.attributes[ATTR_MEDIA_ARTIST] == "Revolutions"
    assert podcast_state.attributes[ATTR_ENTITY_PICTURE].startswith("/api/media_player_proxy/")


async def test_bound_player_readopts_still_playing_stream_across_entry_reload(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=420.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    assert await async_setup_component(hass, "media_source", {})

    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        app_id="music_assistant",
    )
    entry = await _setup_entry(hass, bound_speakers=[speaker.entity_id])
    await hass.async_block_till_done()
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    playing_state = hass.states.get(bound_id)
    assert playing_state is not None
    assert playing_state.state == MediaPlayerState.PLAYING
    play_calls_before = len(speaker.play_media_calls)

    freezer.tick(timedelta(seconds=30))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert len(speaker.play_media_calls) == play_calls_before
    readopted_state = hass.states.get(bound_id)
    assert readopted_state is not None
    assert readopted_state.state == MediaPlayerState.PLAYING
    assert readopted_state.attributes[ATTR_MEDIA_TITLE] == "Dune"
    assert readopted_state.attributes[ATTR_MEDIA_ARTIST] == "Frank Herbert"
    assert readopted_state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(450.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(450.0)


async def test_music_assistant_startup_seek_mutes_until_seek_completes_ignoring_optimistic_position(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    book = server.items_by_id["book-dune"]
    book.in_progress = True
    book.duration = 54745.0
    book.tracks = [FakeAbsTrack(index=1, start_offset=0.0, duration=54745.0, mime_type="audio/mp4")]
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=2091.0,
        duration=54745.0,
        last_update=1700000100000,
    )
    assert await async_setup_component(hass, "media_source", {})

    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        app_id="music_assistant",
        idle_on_pause=True,
        supports_enqueue=True,
        supports_clear_playlist=True,
        track_duration=54745.0,
    )

    seek_started = asyncio.Event()
    release_seek = asyncio.Event()
    muted_during_play_media = False

    original_play_media = speaker.handle_play_media

    async def _recording_play_media(
        media_content_id: str,
        media_content_type: str,
        *,
        enqueue: Any = None,
    ) -> None:
        nonlocal muted_during_play_media
        muted_during_play_media = bool(speaker.is_volume_muted)
        await original_play_media(media_content_id, media_content_type, enqueue=enqueue)

    speaker.handle_play_media = _recording_play_media  # type: ignore[method-assign]

    async def _slow_ma_seek_with_optimistic_position_and_zero_reset(position: float) -> None:
        speaker.service_log.append(("media_seek", position, speaker.state))
        speaker.seek_calls.append(position)
        speaker.media_position = position
        speaker.media_position_updated_at = dt_util.utcnow()
        speaker.write_state()
        seek_started.set()
        await release_seek.wait()
        speaker.complete_seek(1.0)

    assert speaker._entity is not None
    speaker._entity.async_media_seek = (  # type: ignore[method-assign]
        _slow_ma_seek_with_optimistic_position_and_zero_reset
    )

    entry = await _setup_entry(hass, bound_speakers=[speaker.entity_id])
    await hass.async_block_till_done()
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await seek_started.wait()
    await asyncio.sleep(0)

    assert muted_during_play_media is True
    assert speaker.is_volume_muted is True
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_VOLUME_MUTED] is False

    freezer.tick(timedelta(seconds=5))
    release_seek.set()
    await hass.async_block_till_done()

    assert speaker.is_volume_muted is False
    bound_state = hass.states.get(bound_id)
    assert bound_state is not None
    assert bound_state.state == MediaPlayerState.PLAYING
    assert bound_state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(2092.0)


async def test_music_assistant_startup_seek_preserves_preexisting_or_explicit_user_mute(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    book = server.items_by_id["book-dune"]
    book.in_progress = True
    book.duration = 54745.0
    book.tracks = [FakeAbsTrack(index=1, start_offset=0.0, duration=54745.0, mime_type="audio/mp4")]
    server.set_progress(GREG_API_KEY, "book-dune", current_time=600.0, duration=54745.0)
    assert await async_setup_component(hass, "media_source", {})

    hub = FakeSpeakerHub(hass)
    pre_muted = await hub.async_add_speaker(
        "media_player.bedroom_show",
        friendly_name="Bedroom Show",
        content_id_prefix="builtin://track/",
        app_id="music_assistant",
        is_volume_muted=True,
        track_duration=54745.0,
    )
    user_muted = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        app_id="music_assistant",
        is_volume_muted=False,
        track_duration=54745.0,
    )

    seek_started = asyncio.Event()
    release_seek = asyncio.Event()

    async def _slow_seek(position: float) -> None:
        user_muted.seek_calls.append(position)
        seek_started.set()
        await release_seek.wait()
        user_muted.complete_seek(position)

    assert user_muted._entity is not None
    user_muted._entity.async_media_seek = _slow_seek  # type: ignore[method-assign]

    entry = await _setup_entry(hass, bound_speakers=[pre_muted.entity_id, user_muted.entity_id])
    await hass.async_block_till_done()
    bound_ids = {
        hass.states.get(eid).attributes["friendly_name"]: eid
        for eid in _bound_player_entity_ids(hass, entry.entry_id)
    }
    pre_muted_bound = bound_ids["Bedroom Show (ABS - greg)"]
    user_muted_bound = bound_ids["Study Show 8 (ABS - greg)"]

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": pre_muted_bound},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert pre_muted.is_volume_muted is True
    assert pre_muted.volume_mute_calls == []

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": user_muted_bound},
        blocking=True,
    )
    await seek_started.wait()
    await hass.services.async_call(
        "media_player",
        "volume_mute",
        {"entity_id": user_muted_bound, ATTR_MEDIA_VOLUME_MUTED: True},
        blocking=True,
    )
    release_seek.set()
    await hass.async_block_till_done()

    assert user_muted.is_volume_muted is True
    assert hass.states.get(user_muted_bound).attributes[ATTR_MEDIA_VOLUME_MUTED] is True


async def test_music_assistant_pause_during_inflight_seek_preserves_resume_without_read_only(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.items_by_id["book-dune"].in_progress = True
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=2091.0,
        duration=54745.0,
        last_update=1700000100000,
    )
    assert await async_setup_component(hass, "media_source", {})

    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        app_id="music_assistant",
        idle_on_pause=True,
        supports_enqueue=True,
        supports_clear_playlist=True,
        track_duration=54745.0,
    )

    seek_started = asyncio.Event()
    release_seek = asyncio.Event()

    async def _slow_ma_seek(position: float) -> None:
        speaker.service_log.append(("media_seek", position, speaker.state))
        speaker.seek_calls.append(position)
        speaker.media_position = position
        speaker.media_position_updated_at = dt_util.utcnow()
        speaker.write_state()
        seek_started.set()
        await release_seek.wait()
        if speaker.media_content_id is None or speaker.state == MediaPlayerState.IDLE:
            raise HomeAssistantError("The requested media item could not be found.")
        speaker.complete_seek(position)

    assert speaker._entity is not None
    speaker._entity.async_media_seek = _slow_ma_seek  # type: ignore[method-assign]

    def _ma_play_requires_queue() -> None:
        speaker.service_log.append(("media_play", None, speaker.state))
        speaker.play_calls += 1
        if speaker.media_content_id is None:
            raise HomeAssistantError("The queue is empty.")
        speaker.direct_unpause()

    speaker.handle_play = _ma_play_requires_queue  # type: ignore[method-assign]

    entry = await _setup_entry(hass, bound_speakers=[speaker.entity_id])
    await hass.async_block_till_done()
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await seek_started.wait()
    await asyncio.sleep(0)

    freezer.tick(timedelta(seconds=12))
    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await asyncio.sleep(0)

    assert speaker.clear_playlist_calls == 0
    release_seek.set()
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None
    assert session.read_only is False
    assert speaker.is_volume_muted is False
    assert speaker.clear_playlist_calls == 1
    assert server.sync_calls == []
    assert hass.states.get(bound_id).state == MediaPlayerState.PAUSED
    assert hass.states.get(bound_id).attributes[ATTR_MEDIA_POSITION] == pytest.approx(2091.0)

    async def _fast_seek(position: float) -> None:
        speaker.handle_seek(position)

    speaker._entity.async_media_seek = _fast_seek  # type: ignore[method-assign]
    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert speaker.is_volume_muted is False
    resumed_state = hass.states.get(bound_id)
    assert resumed_state is not None
    assert resumed_state.state == MediaPlayerState.PLAYING
    assert resumed_state.attributes[ATTR_MEDIA_POSITION] == pytest.approx(2091.0)


async def test_read_only_bound_player_resume_after_idle_on_pause_reloads_track(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=300.0, duration=3600.0)
    assert await async_setup_component(hass, "media_source", {})

    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        app_id="music_assistant",
        unseekable=True,
        idle_on_pause=True,
        supports_enqueue=True,
        supports_clear_playlist=True,
    )

    def _ma_play_requires_queue() -> None:
        speaker.service_log.append(("media_play", None, speaker.state))
        speaker.play_calls += 1
        if speaker.media_content_id is None:
            raise HomeAssistantError("The queue is empty.")
        speaker.direct_unpause()

    speaker.handle_play = _ma_play_requires_queue  # type: ignore[method-assign]

    entry = await _setup_entry(hass, bound_speakers=[speaker.entity_id])
    await hass.async_block_till_done()
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bound_id,
            ATTR_MEDIA_CONTENT_ID: f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            ATTR_MEDIA_CONTENT_TYPE: "album",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.media_content_id is None

    play_media_count_before = len(speaker.play_media_calls)
    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert len(speaker.play_media_calls) == play_media_count_before + 1
    assert hass.states.get(bound_id).state == MediaPlayerState.PLAYING


async def test_failed_seek_that_leaves_speaker_idle_closes_session_instead_of_leaking_read_only(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.items_by_id["book-dune"].in_progress = True
    server.set_progress(GREG_API_KEY, "book-dune", current_time=2091.0, duration=54745.0)
    assert await async_setup_component(hass, "media_source", {})

    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        app_id="music_assistant",
        supports_enqueue=True,
        supports_clear_playlist=True,
        track_duration=54745.0,
    )

    async def _timeout_and_drop_idle(position: float) -> None:
        speaker.seek_calls.append(position)
        speaker.stop(target_state=MediaPlayerState.IDLE)
        await asyncio.sleep(0)
        raise HomeAssistantError("Timeout waiting for audio data")

    assert speaker._entity is not None
    speaker._entity.async_media_seek = _timeout_and_drop_idle  # type: ignore[method-assign]

    entry = await _setup_entry(hass, bound_speakers=[speaker.entity_id])
    await hass.async_block_till_done()
    bound_id = _bound_player_entity_ids(hass, entry.entry_id)[0]

    await hass.services.async_call(
        "media_player",
        "media_play",
        {"entity_id": bound_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    assert coordinator.get_session_for_speaker(speaker.entity_id) is None
    assert speaker.is_volume_muted is False
    assert server.open_sessions == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(2091.0)
    assert hass.states.get(bound_id).state == MediaPlayerState.IDLE


async def test_bound_player_tracks_speaker_availability(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_library_items(fake_abs_router)
    server = fake_abs_router.default_server
    server.items_by_id["book-dune"].in_progress = True
    assert await async_setup_component(hass, "media_source", {})

    hub = FakeSpeakerHub(hass)
    speaker = await hub.async_add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
    )

    entry = await _setup_entry(
        hass,
        bound_speakers=[speaker.entity_id, "media_player.missing_speaker"],
    )
    await hass.async_block_till_done()

    bound_by_name = {
        hass.states.get(eid).attributes["friendly_name"]: eid
        for eid in _bound_player_entity_ids(hass, entry.entry_id)
    }
    study_bound_id = bound_by_name["Study Show 8 (ABS - greg)"]
    missing_bound_id = bound_by_name["media_player.missing_speaker (ABS - greg)"]

    assert hass.states.get(study_bound_id).state == MediaPlayerState.IDLE
    assert hass.states.get(missing_bound_id).state == STATE_UNAVAILABLE

    assert speaker._entity is not None
    speaker._entity._attr_available = False
    speaker._entity.async_write_ha_state()
    await hass.async_block_till_done()
    assert hass.states.get(study_bound_id).state == STATE_UNAVAILABLE

    speaker._entity._attr_available = True
    speaker._entity.async_write_ha_state()
    await hass.async_block_till_done()
    assert hass.states.get(study_bound_id).state == MediaPlayerState.IDLE
