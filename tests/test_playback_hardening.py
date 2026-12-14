from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components import media_source
from homeassistant.components.media_player import MediaPlayerState
from homeassistant.components.media_source.error import Unresolvable
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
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
from tests.fake_abs import FakeAbsChapter, FakeAbsItem, FakeAbsRouter, FakeAbsTrack
from tests.fake_speaker import FakeSpeakerHub


async def _setup_media_source(hass: HomeAssistant) -> None:
    hass.config.media_dirs = {}
    assert await async_setup_component(hass, "media_source", {})


async def _setup_listener(
    hass: HomeAssistant,
    *,
    entry_id: str = "entry-greg",
    api_key: str = GREG_API_KEY,
    user_id: str = "usr-greg",
    username: str = "greg",
    enabled_libraries: list[str] | None = None,
) -> MockConfigEntry:
    libraries = enabled_libraries or ["lib-audiobooks", "lib-podcasts"]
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
            CONF_BOUND_SPEAKERS: [],
        },
        options={
            CONF_ENABLED_LIBRARIES: libraries,
            CONF_BOUND_SPEAKERS: [],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _seed_multifile_books(fake_abs_router: FakeAbsRouter) -> None:
    server = fake_abs_router.default_server
    server.add_item(
        FakeAbsItem(
            id="book-dune",
            library_id="lib-audiobooks",
            title="Dune",
            author_name="Frank Herbert",
            media_type="book",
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
    )
    server.add_item(
        FakeAbsItem(
            id="book-project-hail-mary",
            library_id="lib-audiobooks",
            title="Project Hail Mary",
            author_name="Andy Weir",
            media_type="book",
            duration=1800.0,
            num_audio_files=1,
        )
    )
    server.add_item(
        FakeAbsItem(
            id="book-foundation",
            library_id="lib-sarah-books",
            title="Foundation",
            author_name="Isaac Asimov",
            media_type="book",
            tracks=[
                FakeAbsTrack(
                    index=1,
                    start_offset=0.0,
                    duration=900.0,
                    title="01.mp3",
                    mime_type="audio/mpeg",
                ),
                FakeAbsTrack(
                    index=2,
                    start_offset=900.0,
                    duration=900.0,
                    title="02.mp3",
                    mime_type="audio/mpeg",
                ),
            ],
        )
    )


async def test_multifile_auto_advance_through_all_tracks_and_closes_after_final_track(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1180.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/1"
    )
    assert speaker.seek_calls == [pytest.approx(1180.0)]

    freezer.tick(timedelta(seconds=20))
    speaker.finish_track()
    await hass.async_block_till_done()

    assert "sess-1" in server.open_sessions
    assert server.close_calls == []
    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/2"
    )
    assert speaker.play_media_calls[-1]["media_content_type"] == "audio/mp4"

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert server.sync_calls[-1]["session_id"] == "sess-1"
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(1220.0)

    freezer.tick(timedelta(seconds=1180))
    speaker.finish_track()
    await hass.async_block_till_done()

    assert "sess-1" in server.open_sessions
    assert server.close_calls == []
    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/3"
    )
    assert speaker.play_media_calls[-1]["media_content_type"] == "audio/mpeg"

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(2420.0)

    freezer.tick(timedelta(seconds=1180))
    speaker.finish_track()
    await hass.async_block_till_done()

    assert "sess-1" not in server.open_sessions
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["session_id"] == "sess-1"
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(3600.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(3600.0)


async def test_multifile_auto_advance_with_buffering_speaker_waits_for_playing(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1190.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
        auto_play=False,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    speaker.finish_buffering()
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(1190.0)]

    freezer.tick(timedelta(seconds=10))
    speaker.finish_track()
    await hass.async_block_till_done()

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/2"
    )
    assert "sess-1" in server.open_sessions
    assert server.close_calls == []

    speaker.finish_buffering()
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert server.sync_calls[-1]["session_id"] == "sess-1"
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(1220.0)


async def test_multifile_manual_stop_mid_track_and_pause_timeout_near_end_close_without_advancing(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1198.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    speaker.pause()
    await hass.async_block_till_done()
    speaker.timeout_to_idle()
    await hass.async_block_till_done()

    assert len(speaker.play_media_calls) == 1
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(1198.0)
    assert "sess-1" not in server.open_sessions


async def test_explicit_media_stop_near_track_end_closes_instead_of_advancing(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1198.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_stop",
        {"entity_id": speaker.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert len(speaker.play_media_calls) == 1
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(1198.0)
    assert "sess-1" not in server.open_sessions


async def test_whole_book_seek_across_tracks_loads_matching_track_and_intra_offset(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
        auto_play=False,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    speaker.finish_buffering()
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(100.0)]

    coordinator = get_playback_coordinator(hass)
    await coordinator.async_seek(speaker.entity_id, 2750.0)
    await hass.async_block_till_done()

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/3"
    )
    assert speaker.play_media_calls[-1]["media_content_type"] == "audio/mpeg"
    assert len(speaker.seek_calls) == 1
    assert server.close_calls == []

    speaker.finish_buffering()
    await hass.async_block_till_done()
    assert speaker.seek_calls[-1] == pytest.approx(350.0)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(2770.0)

    seek_count_before = len(speaker.seek_calls)
    await coordinator.async_seek(speaker.entity_id, 1200.0)
    await hass.async_block_till_done()

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/2"
    )
    assert speaker.play_media_calls[-1]["media_content_type"] == "audio/mp4"
    speaker.finish_buffering()
    await hass.async_block_till_done()
    assert len(speaker.seek_calls) == seek_count_before

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(1220.0)
    assert "sess-1" in server.open_sessions
    assert server.close_calls == []


async def test_whole_book_seek_same_track_while_paused_keeps_paused_and_syncs(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=10))
    speaker.pause()
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    await coordinator.async_seek(speaker.entity_id, 500.0)
    await hass.async_block_till_done()

    assert speaker.seek_calls[-1] == pytest.approx(500.0)
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(500.0)
    sync_count_after_seek = len(server.sync_calls)

    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(server.sync_calls) == sync_count_after_seek


async def test_cross_track_resume_on_buffering_speaker_from_track_three_back_to_track_one(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=2500.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
        auto_play=False,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    speaker.finish_buffering()
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(100.0)]

    freezer.tick(timedelta(seconds=10))
    speaker.pause()
    await hass.async_block_till_done()

    server.set_progress(GREG_API_KEY, "book-dune", current_time=300.0, duration=3600.0)
    speaker.direct_unpause()
    await hass.async_block_till_done()

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/1"
    )
    assert server.close_calls == []

    speaker.finish_buffering()
    await hass.async_block_till_done()
    assert speaker.seek_calls[-1] == pytest.approx(300.0)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(320.0)


async def test_room_to_room_handoff_stops_and_closes_first_speaker_before_reading_remote_position(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")
    bedroom = hub.add_speaker("media_player.bedroom", friendly_name="Bedroom")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=15))
    requests_before_handoff = len(server.requests)

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bedroom.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert living_room.stop_calls == 1
    assert living_room.state == "idle"
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["session_id"] == "sess-1"
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(115.0)
    assert server.close_calls[0]["body"]["timeListened"] == pytest.approx(15.0)

    handoff_paths = [
        (req.method, req.url.path) for req in server.requests[requests_before_handoff:]
    ]
    close_idx = handoff_paths.index(("POST", "/api/session/sess-1/close"))
    progress_idx = handoff_paths.index(("GET", "/api/me/progress/book-dune"))
    play_idx = handoff_paths.index(("POST", "/api/items/book-dune/play"))
    assert close_idx < progress_idx < play_idx

    assert bedroom.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-2/track/1"
    )
    assert bedroom.seek_calls == [pytest.approx(115.0)]
    assert set(server.open_sessions.keys()) == {"sess-2"}
    coordinator = get_playback_coordinator(hass)
    assert coordinator.get_session_for_speaker(living_room.entity_id) is None
    assert coordinator.get_session_for_speaker(bedroom.entity_id) is not None


async def test_room_to_room_handoff_from_paused_speaker_preserves_remote_progress(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")
    bedroom = hub.add_speaker("media_player.bedroom", friendly_name="Bedroom")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=10))
    living_room.pause()
    await hass.async_block_till_done()

    server.set_progress(GREG_API_KEY, "book-dune", current_time=1500.0, duration=3600.0)

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": bedroom.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert living_room.stop_calls == 1
    assert server.close_calls[0]["body"] == {}
    assert bedroom.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-2/track/2"
    )
    assert bedroom.seek_calls == [pytest.approx(300.0)]
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1500.0)


async def test_room_to_room_handoff_from_read_only_speaker_closes_empty(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1500.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    kitchen = hub.add_speaker(
        "media_player.kitchen",
        friendly_name="Kitchen",
        unseekable=True,
    )
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": kitchen.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert kitchen.stop_calls == 1
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}
    assert living_room.seek_calls == [pytest.approx(300.0)]
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1500.0)


async def test_multi_listener_isolation_on_different_speakers(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    server.set_progress(SARAH_API_KEY, "book-foundation", current_time=400.0, duration=1800.0)
    await _setup_media_source(hass)
    greg_entry = await _setup_listener(hass)
    sarah_entry = await _setup_listener(
        hass,
        entry_id="entry-sarah",
        api_key=SARAH_API_KEY,
        user_id="usr-sarah",
        username="sarah",
        enabled_libraries=["lib-sarah-books"],
    )

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")
    office = hub.add_speaker("media_player.office", friendly_name="Office")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{greg_entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": office.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{sarah_entry.entry_id}/book-foundation",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert living_room.stop_calls == 0
    assert office.stop_calls == 0
    assert set(server.open_sessions.keys()) == {"sess-1", "sess-2"}
    assert server.close_calls == []

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(120.0)
    assert server.get_progress(SARAH_API_KEY, "book-foundation")["currentTime"] == pytest.approx(
        420.0
    )

    living_room.stop()
    await hass.async_block_till_done()

    assert set(server.open_sessions.keys()) == {"sess-2"}
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["user_id"] == "usr-greg"

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.get_progress(SARAH_API_KEY, "book-foundation")["currentTime"] == pytest.approx(
        440.0
    )


async def test_second_listener_starting_on_same_speaker_closes_first_listener_session(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    server.set_progress(SARAH_API_KEY, "book-foundation", current_time=400.0, duration=1800.0)
    await _setup_media_source(hass)
    greg_entry = await _setup_listener(hass)
    sarah_entry = await _setup_listener(
        hass,
        entry_id="entry-sarah",
        api_key=SARAH_API_KEY,
        user_id="usr-sarah",
        username="sarah",
        enabled_libraries=["lib-sarah-books"],
    )

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{greg_entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=12))

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{sarah_entry.entry_id}/book-foundation",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert len(server.close_calls) == 1
    assert server.close_calls[0]["user_id"] == "usr-greg"
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(112.0)
    assert set(server.open_sessions.keys()) == {"sess-2"}
    assert server.open_sessions["sess-2"].user_id == "usr-sarah"


async def test_external_takeover_while_playing_saves_old_state_and_stops_tracking(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=15))
    speaker.take_over("spotify:track:unrelated-123", media_content_type="music", media_position=0.0)
    await hass.async_block_till_done()

    assert "sess-1" not in server.open_sessions
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(115.0)
    assert server.close_calls[0]["body"]["timeListened"] == pytest.approx(15.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(115.0)
    assert get_playback_coordinator(hass).get_session_for_speaker(speaker.entity_id) is None

    sync_count = len(server.sync_calls)
    close_count = len(server.close_calls)
    patch_count = len(server.patch_progress_calls)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    speaker.pause()
    await hass.async_block_till_done()
    speaker.stop()
    await hass.async_block_till_done()

    assert len(server.sync_calls) == sync_count
    assert len(server.close_calls) == close_count
    assert len(server.patch_progress_calls) == patch_count
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(115.0)


async def test_external_takeover_while_paused_closes_without_unpause_reconcile(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=10))
    speaker.pause()
    await hass.async_block_till_done()

    play_media_calls_before = len(speaker.play_media_calls)
    seek_calls_before = len(speaker.seek_calls)

    speaker.take_over(
        "https://ha.local/api/tts_proxy/announcement.mp3",
        media_content_type="audio/mpeg",
        media_position=0.0,
    )
    await hass.async_block_till_done()

    assert len(speaker.play_media_calls) == play_media_calls_before
    assert len(speaker.seek_calls) == seek_calls_before
    assert get_playback_coordinator(hass).get_session_for_speaker(speaker.entity_id) is None
    assert "sess-1" not in server.open_sessions
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(110.0)
    assert server.close_calls[0]["body"]["timeListened"] == pytest.approx(0.0)


async def test_external_takeover_in_read_only_playback_closes_empty(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1500.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.kitchen",
        friendly_name="Kitchen",
        unseekable=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    speaker.take_over("https://youtube.com/watch?v=abc", media_content_type="video")
    await hass.async_block_till_done()

    assert "sess-1" not in server.open_sessions
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1500.0)


async def test_config_entry_unload_closes_only_that_entry_sessions_with_live_position(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    server.set_progress(SARAH_API_KEY, "book-foundation", current_time=400.0, duration=1800.0)
    await _setup_media_source(hass)
    greg_entry = await _setup_listener(hass)
    sarah_entry = await _setup_listener(
        hass,
        entry_id="entry-sarah",
        api_key=SARAH_API_KEY,
        user_id="usr-sarah",
        username="sarah",
        enabled_libraries=["lib-sarah-books"],
    )

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")
    office = hub.add_speaker("media_player.office", friendly_name="Office")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{greg_entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": office.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{sarah_entry.entry_id}/book-foundation",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=14))
    assert await hass.config_entries.async_unload(greg_entry.entry_id)
    await hass.async_block_till_done()

    assert len(server.close_calls) == 1
    assert server.close_calls[0]["session_id"] == "sess-1"
    assert server.close_calls[0]["user_id"] == "usr-greg"
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(114.0)
    assert server.close_calls[0]["body"]["timeListened"] == pytest.approx(14.0)
    assert set(server.open_sessions.keys()) == {"sess-2"}

    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.get_progress(SARAH_API_KEY, "book-foundation")["currentTime"] == pytest.approx(
        420.0
    )


async def test_config_entry_unload_uses_empty_close_when_no_valid_position_or_read_only(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1500.0, duration=3600.0)
    server.set_progress(SARAH_API_KEY, "book-foundation", current_time=500.0, duration=1800.0)
    await _setup_media_source(hass)
    greg_entry = await _setup_listener(hass)
    sarah_entry = await _setup_listener(
        hass,
        entry_id="entry-sarah",
        api_key=SARAH_API_KEY,
        user_id="usr-sarah",
        username="sarah",
        enabled_libraries=["lib-sarah-books"],
    )

    hub = FakeSpeakerHub(hass)
    cast = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
        auto_play=False,
    )
    kitchen = hub.add_speaker(
        "media_player.kitchen",
        friendly_name="Kitchen",
        unseekable=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": cast.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{greg_entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": kitchen.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{sarah_entry.entry_id}/book-foundation",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(greg_entry.entry_id)
    assert await hass.config_entries.async_unload(sarah_entry.entry_id)
    await hass.async_block_till_done()

    assert len(server.close_calls) == 2
    assert server.close_calls[0]["body"] == {}
    assert server.close_calls[1]["body"] == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1500.0)
    assert server.get_progress(SARAH_API_KEY, "book-foundation")["currentTime"] == pytest.approx(
        500.0
    )


async def test_homeassistant_stop_closes_all_open_sessions_cleanly(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    server.set_progress(SARAH_API_KEY, "book-foundation", current_time=400.0, duration=1800.0)
    await _setup_media_source(hass)
    greg_entry = await _setup_listener(hass)
    sarah_entry = await _setup_listener(
        hass,
        entry_id="entry-sarah",
        api_key=SARAH_API_KEY,
        user_id="usr-sarah",
        username="sarah",
        enabled_libraries=["lib-sarah-books"],
    )

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")
    office = hub.add_speaker("media_player.office", friendly_name="Office")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{greg_entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": office.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{sarah_entry.entry_id}/book-foundation",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=10))
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert server.open_sessions == {}
    assert len(server.close_calls) == 2
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(110.0)
    assert server.get_progress(SARAH_API_KEY, "book-foundation")["currentTime"] == pytest.approx(
        410.0
    )
    coordinator = get_playback_coordinator(hass)
    assert coordinator.get_session_for_speaker(living_room.entity_id) is None
    assert coordinator.get_session_for_speaker(office.entity_id) is None


async def test_unloading_all_entries_cleans_up_stop_listener_and_reload_reattaches(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    assert await async_setup_component(hass, "media_player", {})

    baseline_stop_listeners = hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)
    entry = await _setup_listener(hass)
    assert (
        hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0) == baseline_stop_listeners + 1
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0) == baseline_stop_listeners

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert (
        hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0) == baseline_stop_listeners + 1
    )

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=5))
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert server.open_sessions == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(105.0)


async def test_session_listener_notifies_on_lifecycle_events_and_unsubscribes(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1180.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")
    bedroom = hub.add_speaker("media_player.bedroom", friendly_name="Bedroom")

    coordinator = get_playback_coordinator(hass)
    living_events: list[tuple[str | None, int | None, bool | None]] = []
    bedroom_events: list[str | None] = []

    unsub_living = coordinator.register_session_listener(
        living_room.entity_id,
        lambda session: living_events.append(
            (
                session.session_id if session is not None else None,
                session.current_track.index if session is not None else None,
                session.is_paused if session is not None else None,
            )
        ),
    )
    unsub_bedroom = coordinator.register_session_listener(
        bedroom.entity_id,
        lambda session: bedroom_events.append(session.session_id if session is not None else None),
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert ("sess-1", 1, False) in living_events
    assert bedroom_events == []

    freezer.tick(timedelta(seconds=20))
    living_room.finish_track()
    await hass.async_block_till_done()
    assert ("sess-1", 2, False) in living_events

    freezer.tick(timedelta(seconds=10))
    living_room.pause()
    await hass.async_block_till_done()
    assert ("sess-1", 2, True) in living_events

    living_room.take_over("spotify:track:999", media_content_type="music")
    await hass.async_block_till_done()
    assert living_events[-1] == (None, None, None)

    count_before_unsub = len(living_events)
    unsub_living()
    unsub_bedroom()

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(living_events) == count_before_unsub


async def test_playing_wait_timeout_closes_session_empty_on_initial_start(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=500.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
        auto_play=False,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert "sess-1" in server.open_sessions
    assert speaker.seek_calls == []

    freezer.tick(timedelta(seconds=36))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "sess-1" not in server.open_sessions
    assert get_playback_coordinator(hass).get_session_for_speaker(speaker.entity_id) is None
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(500.0)
    assert speaker.seek_calls == []
    assert any("Timed out waiting" in rec.message for rec in caplog.records)


async def test_buffering_to_stopped_before_playing_closes_session_empty(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=500.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
        auto_play=False,
    )

    for target_state, expected_session in (
        (MediaPlayerState.IDLE, "sess-1"),
        (MediaPlayerState.OFF, "sess-2"),
    ):
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": speaker.entity_id,
                "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
                "media_content_type": "audio/mpeg",
            },
            blocking=True,
        )
        await hass.async_block_till_done()
        assert expected_session in server.open_sessions

        speaker.stop(target_state=target_state)
        await hass.async_block_till_done()

        assert expected_session not in server.open_sessions
        assert get_playback_coordinator(hass).get_session_for_speaker(speaker.entity_id) is None

    assert [call["body"] for call in server.close_calls] == [{}, {}]
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(500.0)
    assert speaker.seek_calls == []
    assert any("before playback started" in rec.message for rec in caplog.records)


async def test_playing_wait_timeout_closes_session_empty_on_cross_track_reload(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
        auto_play=False,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    speaker.finish_buffering()
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(100.0)]

    freezer.tick(timedelta(seconds=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert "sess-1" in server.open_sessions

    coordinator = get_playback_coordinator(hass)
    await coordinator.async_seek(speaker.entity_id, 2750.0)
    await hass.async_block_till_done()
    assert speaker.state == MediaPlayerState.BUFFERING

    freezer.tick(timedelta(seconds=36))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "sess-1" not in server.open_sessions
    assert coordinator.get_session_for_speaker(speaker.entity_id) is None
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}


@pytest.mark.parametrize("auth_status", [401, 403])
async def test_session_open_auth_error_triggers_reauth(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    auth_status: int,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    server.auth_error_status = auth_status
    server.revoke_key(GREG_API_KEY)

    with pytest.raises(Unresolvable):
        await media_source.async_resolve_media(
            hass,
            f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            speaker.entity_id,
        )
    await hass.async_block_till_done()

    reauth_flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]
    assert len(reauth_flows) == 1


@pytest.mark.parametrize("failure_mode", ["close", "patch_fallback"])
async def test_session_close_and_patch_auth_error_triggers_reauth(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
    failure_mode: str,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=10))
    if failure_mode == "close":
        server.auth_error_status = 401
        server.revoke_key(GREG_API_KEY)
    else:
        server.expire_session("sess-1")
        server.status_overrides["/api/me/progress/book-dune"] = 403

    speaker.stop()
    await hass.async_block_till_done()

    reauth_flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]
    assert len(reauth_flows) == 1


@pytest.mark.parametrize(
    "close_trigger",
    ["pause_timeout", "external_takeover", "switch_item", "room_handoff", "unload"],
)
async def test_paused_session_close_never_overwrites_newer_remote_position(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
    close_trigger: str,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")
    bedroom = hub.add_speaker("media_player.bedroom", friendly_name="Bedroom")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=20))
    living_room.pause()
    await hass.async_block_till_done()
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(120.0)

    server.set_progress(GREG_API_KEY, "book-dune", current_time=950.0, duration=3600.0)

    if close_trigger == "pause_timeout":
        living_room.timeout_to_idle()
    elif close_trigger == "external_takeover":
        living_room.take_over("spotify:track:999", media_content_type="music")
    elif close_trigger == "switch_item":
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": living_room.entity_id,
                "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-project-hail-mary",
                "media_content_type": "audio/mpeg",
            },
            blocking=True,
        )
    elif close_trigger == "room_handoff":
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": bedroom.entity_id,
                "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-project-hail-mary",
                "media_content_type": "audio/mpeg",
            },
            blocking=True,
        )
    elif close_trigger == "unload":
        assert await hass.config_entries.async_unload(entry.entry_id)

    await hass.async_block_till_done()

    dune_closes = [call for call in server.close_calls if call["item_id"] == "book-dune"]
    assert len(dune_closes) == 1
    assert dune_closes[0]["body"] == {}
    assert server.patch_progress_calls == []
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(950.0)


async def test_paused_session_close_writes_empty_when_remote_check_fails_after_pause_sync(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    living_room = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": living_room.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=20))
    living_room.pause()
    await hass.async_block_till_done()

    server.set_progress(GREG_API_KEY, "book-dune", current_time=950.0, duration=3600.0)
    server.status_overrides["/api/me/progress/book-dune"] = 500

    living_room.timeout_to_idle()
    await hass.async_block_till_done()

    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}
    assert server.patch_progress_calls == []
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(950.0)


async def test_cross_track_reload_waits_for_new_stream_url_while_speaker_reports_old_playing(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(100.0)]

    speaker.defer_play_media_state = True
    coordinator = get_playback_coordinator(hass)
    await coordinator.async_seek(speaker.entity_id, 2750.0)
    await hass.async_block_till_done()

    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None
    assert session.reloading_track is True
    assert len(speaker.seek_calls) == 1

    speaker.media_position = 105.0
    speaker.write_state()
    await hass.async_block_till_done()
    assert session.reloading_track is True
    assert len(speaker.seek_calls) == 1

    speaker.apply_pending_play()
    await hass.async_block_till_done()

    assert session.reloading_track is False
    assert speaker.seek_calls[-1] == pytest.approx(350.0)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(2770.0)


async def test_cross_track_reload_times_out_when_speaker_stays_on_old_playing_url(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    speaker.defer_play_media_state = True
    coordinator = get_playback_coordinator(hass)
    await coordinator.async_seek(speaker.entity_id, 2750.0)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=36))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "sess-1" not in server.open_sessions
    assert coordinator.get_session_for_speaker(speaker.entity_id) is None
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}


@pytest.mark.parametrize("resume_mode", ["direct_unpause", "bound_resume"])
async def test_paused_seek_on_chromecast_late_seek_defers_until_playing(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
    resume_mode: str,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(100.0)]

    freezer.tick(timedelta(seconds=10))
    speaker.pause()
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    await coordinator.async_seek(speaker.entity_id, 450.0)
    await hass.async_block_till_done()

    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None
    assert session.read_only is False
    assert session.pending_seek_offset == pytest.approx(450.0)
    assert len(speaker.seek_calls) == 1

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert coordinator.get_session_for_speaker(speaker.entity_id) is session

    if resume_mode == "direct_unpause":
        speaker.direct_unpause()
    else:
        await coordinator.async_resume_paused_session(speaker.entity_id)
    await hass.async_block_till_done()

    assert session.read_only is False
    assert session.pending_seek_offset is None
    assert speaker.seek_calls[-1] == pytest.approx(450.0)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(470.0)


async def test_paused_seek_on_unseekable_speaker_degrades_after_reaching_playing(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.kitchen",
        friendly_name="Kitchen",
        unseekable=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=10))
    speaker.pause()
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    await coordinator.async_seek(speaker.entity_id, 450.0)
    await hass.async_block_till_done()

    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None
    assert session.read_only is False
    assert session.pending_seek_offset == pytest.approx(450.0)

    speaker.direct_unpause()
    await hass.async_block_till_done()

    assert session.read_only is True
    assert session.pending_seek_offset is None
    assert speaker.seek_calls == []


async def test_wrapped_stream_url_prefix_does_not_trigger_false_takeover(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=600.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None
    assert speaker.seek_calls == [pytest.approx(600.0)]
    assert server.close_calls == []

    freezer.tick(timedelta(seconds=20))
    speaker.media_position = 620.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert coordinator.get_session_for_speaker(speaker.entity_id) is session
    assert server.close_calls == []
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(620.0)

    await coordinator.async_seek(speaker.entity_id, 1500.0)
    await hass.async_block_till_done()
    assert coordinator.get_session_for_speaker(speaker.entity_id) is session
    assert session.current_track.index == 2
    assert speaker.seek_calls[-1] == pytest.approx(300.0)
    assert server.close_calls == []

    speaker.take_over("builtin://track/https://other.example/song.mp3")
    await hass.async_block_till_done()
    assert coordinator.get_session_for_speaker(speaker.entity_id) is None
    assert len(server.close_calls) == 1


async def test_stream_url_track_index_prefix_collision_still_triggers_takeover(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None
    assert session.stream_url.endswith("/track/1")

    speaker.take_over(f"{session.stream_url}0")
    await hass.async_block_till_done()

    assert coordinator.get_session_for_speaker(speaker.entity_id) is None
    assert len(server.close_calls) == 1


async def test_stale_previous_stream_state_ticks_do_not_close_new_session(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=600.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
    )
    speaker.state = MediaPlayerState.PLAYING
    speaker.media_content_id = (
        f"builtin://track/{DEFAULT_SERVER_URL}/public/session/old-pre-restart/track/1"
    )
    speaker.media_position = 12.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    speaker.defer_play_media_state = True

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None

    for stale_pos in (13.0, 14.0):
        freezer.tick(timedelta(seconds=1))
        speaker.media_position = stale_pos
        speaker.media_position_updated_at = dt_util.utcnow()
        speaker.write_state()
        await hass.async_block_till_done()

    assert coordinator.get_session_for_speaker(speaker.entity_id) is session
    assert server.close_calls == []
    assert speaker.seek_calls == []

    speaker.apply_pending_play()
    await hass.async_block_till_done()

    assert coordinator.get_session_for_speaker(speaker.entity_id) is session
    assert speaker.seek_calls == [pytest.approx(600.0)]
    assert server.close_calls == []

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(620.0)


async def test_transient_idle_during_media_seek_does_not_close_abs_session(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        idle_during_seek=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None

    await coordinator.async_seek(speaker.entity_id, 900.0)
    await hass.async_block_till_done()

    assert coordinator.get_session_for_speaker(speaker.entity_id) is session
    assert server.close_calls == []
    assert session.session_id in server.open_sessions

    freezer.tick(timedelta(seconds=1))
    speaker.complete_seek(900.0)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert server.close_calls == []
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(920.0)


async def test_ignored_seek_never_clobbers_remote_position_on_stop_or_timeout(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=800.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        ignore_seek=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=6))
    speaker.media_position = 6.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    speaker.stop()
    await hass.async_block_till_done()

    assert server.sync_calls == []
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(800.0)


async def test_playing_wait_timeout_allows_25s_buffering_before_closing_at_35s(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=500.0, duration=3600.0)
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        auto_play=False,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None

    freezer.tick(timedelta(seconds=25))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert coordinator.get_session_for_speaker(speaker.entity_id) is session
    assert server.close_calls == []

    speaker.finish_buffering()
    await hass.async_block_till_done()

    assert speaker.seek_calls == [pytest.approx(500.0)]


async def test_seek_landing_rejects_early_position_within_old_15s_window(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=19.94,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        ignore_seek=True,
        idle_on_pause=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=5))
    speaker.media_position = 5.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": speaker.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert server.sync_calls == []
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(19.94)


async def test_music_assistant_post_seek_zero_reset_tracks_relative_position(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=115.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        idle_on_pause=True,
        app_id="music_assistant",
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(115.0)]

    freezer.tick(timedelta(seconds=1))
    speaker.media_position = 0.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=19))
    speaker.media_position = 18.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(133.0)

    freezer.tick(timedelta(seconds=4))
    speaker.media_position = 22.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": speaker.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(137.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(137.0)


async def test_non_ma_speaker_post_seek_drop_to_zero_enters_read_only(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=115.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room",
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=1))
    speaker.media_position = 0.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None
    assert session.read_only is True

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls == []
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(115.0)


async def test_sendspin_pause_and_stop_clear_speaker_playlist_and_preserve_paused_session(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=850.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        idle_on_pause=True,
        app_id="music_assistant",
        supports_clear_playlist=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(850.0)]

    freezer.tick(timedelta(seconds=5))
    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": speaker.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    session = coordinator.get_session_for_speaker(speaker.entity_id)
    assert session is not None
    assert session.is_paused is True
    assert session.speaker_idled_on_pause is True
    assert speaker.clear_playlist_calls == 1
    assert speaker.media_content_id is None
    assert coordinator.get_extrapolated_position(speaker.entity_id) == pytest.approx(855.0)

    speaker.handle_volume_set(0.65)
    await hass.async_block_till_done()
    assert coordinator.get_session_for_speaker(speaker.entity_id) is session
    assert session.is_paused is True

    await coordinator.async_resume_paused_session(speaker.entity_id)
    await hass.async_block_till_done()
    assert session.is_paused is False
    assert speaker.seek_calls[-1] == pytest.approx(855.0)
    assert speaker.media_content_id is not None

    freezer.tick(timedelta(seconds=10))
    await hass.services.async_call(
        "media_player",
        "media_stop",
        {"entity_id": speaker.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert coordinator.get_session_for_speaker(speaker.entity_id) is None
    assert speaker.clear_playlist_calls == 2
    assert speaker.media_content_id is None
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(865.0)


async def test_external_takeover_does_not_clear_music_playlist_after_paused_idle(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=850.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        idle_on_pause=True,
        app_id="music_assistant",
        supports_clear_playlist=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=5))
    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": speaker.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.clear_playlist_calls == 1

    await speaker.handle_play_media("library://track/38533", "music")
    await hass.async_block_till_done()

    coordinator = get_playback_coordinator(hass)
    assert coordinator.get_session_for_speaker(speaker.entity_id) is None
    assert speaker.clear_playlist_calls == 1
    assert speaker.media_content_id == "builtin://track/library://track/38533"
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(855.0)


async def test_sendspin_direct_play_from_idle_after_zero_reset_reconciles_to_bookmark(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=850.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        idle_on_pause=True,
        app_id="music_assistant",
        supports_clear_playlist=False,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(850.0)]

    freezer.tick(timedelta(seconds=1))
    speaker.media_position = 0.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=5))
    speaker.media_position = 5.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.services.async_call(
        "media_player",
        "media_pause",
        {"entity_id": speaker.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(855.0)

    freezer.tick(timedelta(seconds=2))
    speaker.state = MediaPlayerState.PLAYING
    speaker.media_position = 0.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    assert speaker.seek_calls[-1] == pytest.approx(855.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(855.0)


async def test_restart_readopts_delayed_music_assistant_stream_with_seek_base_and_reloads_on_seek(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=598.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        idle_on_pause=True,
        app_id="music_assistant",
        supports_clear_playlist=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(598.0)]
    original_content_id = speaker.media_content_id
    assert original_content_id is not None
    assert "/sess-1/track/1" in original_content_id
    play_calls_before_restart = len(speaker.play_media_calls)

    freezer.tick(timedelta(seconds=1))
    speaker.media_position = 0.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=312))
    speaker.media_position = 312.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(910.0)
    assert server.open_sessions == {}

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    hass.data.pop(DOMAIN, None)

    speaker.state = "unavailable"
    speaker.write_state()
    await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    new_coordinator = get_playback_coordinator(hass)
    assert new_coordinator.get_session_for_speaker(speaker.entity_id) is None

    freezer.tick(timedelta(seconds=100))
    speaker.state = MediaPlayerState.PLAYING
    speaker.media_content_id = original_content_id
    speaker.media_position = 412.0
    speaker.media_position_updated_at = dt_util.utcnow()
    speaker.write_state()
    await hass.async_block_till_done()

    assert len(speaker.play_media_calls) == play_calls_before_restart
    adopted = new_coordinator.get_session_for_speaker(speaker.entity_id)
    assert adopted is not None
    assert adopted.session_id == "sess-2"
    assert adopted.seek_position_base == pytest.approx(598.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1010.0)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1030.0)

    await new_coordinator.async_seek(speaker.entity_id, 1150.0)
    await hass.async_block_till_done()
    assert len(speaker.play_media_calls) == play_calls_before_restart + 1
    assert "/sess-2/track/1" in (speaker.media_content_id or "")
    assert speaker.seek_calls[-1] == pytest.approx(1150.0)


async def test_restart_discards_persisted_session_when_speaker_stopped_during_reboot(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_multifile_books(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=300.0,
        duration=3600.0,
        last_update=1700000100000,
    )
    await _setup_media_source(hass)
    entry = await _setup_listener(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.study_show_8",
        friendly_name="Study Show 8",
        content_id_prefix="builtin://track/",
        supports_clear_playlist=True,
    )

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=15))
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(315.0)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    hass.data.pop(DOMAIN, None)

    speaker.state = MediaPlayerState.IDLE
    speaker.write_state()
    await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    new_coordinator = get_playback_coordinator(hass)
    assert new_coordinator.get_session_for_speaker(speaker.entity_id) is None
    assert speaker.clear_playlist_calls == 1
    assert speaker.media_content_id is None
    assert server.open_sessions == {}
