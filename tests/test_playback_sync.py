from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components import media_source
from homeassistant.components.media_source.error import Unresolvable
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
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
from tests.conftest import DEFAULT_SERVER_URL, GREG_API_KEY
from tests.fake_abs import FakeAbsChapter, FakeAbsEpisode, FakeAbsItem, FakeAbsRouter, FakeAbsTrack
from tests.fake_speaker import FakeSpeakerHub


async def _setup_listener_and_media_source(
    hass: HomeAssistant,
    *,
    entry_id: str = "entry-greg",
) -> MockConfigEntry:
    hass.config.media_dirs = {}
    assert await async_setup_component(hass, "media_source", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        unique_id=build_unique_id(DEFAULT_SERVER_URL, "usr-greg"),
        title="greg (abs.example.com)",
        data={
            CONF_SERVER_URL: DEFAULT_SERVER_URL,
            CONF_API_KEY: GREG_API_KEY,
            CONF_USER_ID: "usr-greg",
            CONF_USERNAME: "greg",
            CONF_ENABLED_LIBRARIES: ["lib-audiobooks", "lib-podcasts"],
            CONF_BOUND_SPEAKERS: [],
        },
        options={
            CONF_ENABLED_LIBRARIES: ["lib-audiobooks", "lib-podcasts"],
            CONF_BOUND_SPEAKERS: [],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _seed_sample_media(fake_abs_router: FakeAbsRouter) -> None:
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
                    title="02.mp3",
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
                ),
            ],
        )
    )


async def test_resolve_audiobook_opens_session_and_returns_direct_track_url(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1500.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    play_media = await media_source.async_resolve_media(
        hass,
        f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
        "media_player.living_room",
    )

    assert play_media.url == f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/2"
    assert play_media.mime_type == "audio/mp4"
    assert GREG_API_KEY not in play_media.url
    assert "sess-1" in server.open_sessions


async def test_resolve_rejects_talkback_and_missing_speakers(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    hub.add_speaker(
        "media_player.front_door_talkback",
        friendly_name="Front Door Camera",
        talkback=True,
    )

    with pytest.raises(Unresolvable, match="PAUSE"):
        await media_source.async_resolve_media(
            hass,
            f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_player.front_door_talkback",
        )

    with pytest.raises(Unresolvable, match="not found|unavailable|Speaker"):
        await media_source.async_resolve_media(
            hass,
            f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            "media_player.nonexistent",
        )

    assert not server.open_sessions


async def test_resolve_rejects_unavailable_speaker(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.study_show_8", friendly_name="Study Show 8")
    speaker.state = STATE_UNAVAILABLE
    speaker.write_state()

    with pytest.raises(Unresolvable, match="unavailable"):
        await media_source.async_resolve_media(
            hass,
            f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune",
            speaker.entity_id,
        )

    assert not server.open_sessions


async def test_progress_404_starts_at_track_one_zero(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_sample_media(fake_abs_router)
    entry = await _setup_listener_and_media_source(hass)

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
    assert speaker.seek_calls == []


@pytest.mark.parametrize("wrapper", [None, "mediaProgress"])
async def test_progress_multi_entry_uses_max_last_update(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    wrapper: str | None,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.multi_entry_progress_wrapper = wrapper
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=200.0,
        duration=3600.0,
        last_update=1700000001000,
    )
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=2700.0,
        duration=3600.0,
        last_update=1700000009000,
        append=True,
    )
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=1400.0,
        duration=3600.0,
        last_update=1700000005000,
        append=True,
    )
    entry = await _setup_listener_and_media_source(hass)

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
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/3"
    )
    assert speaker.seek_calls == [pytest.approx(300.0)]


async def test_finished_item_restarts_at_zero(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "book-dune",
        current_time=3595.0,
        duration=3600.0,
        is_finished=True,
    )
    entry = await _setup_listener_and_media_source(hass)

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
    assert speaker.seek_calls == []


async def test_explicit_chapter_click_overrides_remote_position_and_syncs_forward(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/chapter/{entry.entry_id}/book-dune/2",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/2"
    )
    assert speaker.seek_calls == [pytest.approx(300.0)]

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(1520.0)


async def test_resolve_podcast_episode_uses_episode_routes(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=420.0,
        duration=1800.0,
    )
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-history/ep-101",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/1"
    )
    assert speaker.play_media_calls[-1]["media_content_type"] == "audio/mpeg"
    assert speaker.seek_calls == [pytest.approx(420.0)]
    progress_reqs = [
        req
        for req in server.requests
        if req.method == "GET" and req.url.path == "/api/me/progress/pod-history/ep-101"
    ]
    play_reqs = [
        req
        for req in server.requests
        if req.method == "POST" and req.url.path == "/api/items/pod-history/play/ep-101"
    ]
    assert len(progress_reqs) == 1
    assert len(play_reqs) == 1


async def test_chromecast_late_seek_waits_for_playing_before_seeking(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1500.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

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

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/2"
    )
    assert speaker.seek_calls == []
    assert server.sync_calls == []
    assert server.patch_progress_calls == []

    speaker.finish_buffering()
    await hass.async_block_till_done()

    assert speaker.seek_calls == [pytest.approx(300.0)]
    assert server.sync_calls == []
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1500.0)


async def test_unseekable_speaker_degrades_to_read_only_playback(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1500.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.kitchen",
        friendly_name="Kitchen Speaker",
        unseekable=True,
    )

    with caplog.at_level(logging.WARNING, logger="custom_components.abs_ha_player"):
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

        freezer.tick(timedelta(seconds=20))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        speaker.pause()
        await hass.async_block_till_done()

        speaker.stop()
        await hass.async_block_till_done()

    assert speaker.seek_calls == []
    assert server.sync_calls == []
    assert server.patch_progress_calls == []
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1500.0)
    assert "Read-Only Playback" in caplog.text


async def test_positionless_speaker_degrades_to_read_only_playback(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=0.5, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.bedroom",
        friendly_name="Bedroom Speaker",
        omit_position=True,
    )

    with caplog.at_level(logging.WARNING, logger="custom_components.abs_ha_player"):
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

        freezer.tick(timedelta(seconds=20))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        speaker.pause()
        await hass.async_block_till_done()

        speaker.stop()
        await hass.async_block_till_done()

    assert server.sync_calls == []
    assert server.patch_progress_calls == []
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(0.5)
    assert "Read-Only Playback" in caplog.text


async def test_periodic_sync_pause_and_pause_to_idle_close(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=1500.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room",
        omit_position_on_stop=True,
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

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(server.sync_calls) == 1
    assert server.sync_calls[0]["body"]["currentTime"] == pytest.approx(1520.0)
    assert server.sync_calls[0]["body"]["timeListened"] == pytest.approx(20.0)
    assert server.sync_calls[0]["body"]["duration"] == pytest.approx(3600.0)

    freezer.tick(timedelta(seconds=8))
    speaker.pause()
    await hass.async_block_till_done()

    assert len(server.sync_calls) == 2
    assert server.sync_calls[1]["body"]["currentTime"] == pytest.approx(1528.0)
    assert server.sync_calls[1]["body"]["timeListened"] == pytest.approx(8.0)
    assert "sess-1" in server.open_sessions
    assert server.close_calls == []

    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(server.sync_calls) == 2

    speaker.timeout_to_idle()
    await hass.async_block_till_done()

    assert "sess-1" not in server.open_sessions
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(1528.0)
    assert server.close_calls[0]["body"]["timeListened"] == pytest.approx(0.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1528.0)


async def test_stop_from_playing_preserves_old_state_even_when_stopped_reports_zero(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.office",
        friendly_name="Office Speaker",
        zero_position_on_stop=True,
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

    freezer.tick(timedelta(seconds=12))
    speaker.stop()
    await hass.async_block_till_done()

    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(112.0)
    assert server.close_calls[0]["body"]["timeListened"] == pytest.approx(12.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(112.0)


async def test_expired_session_falls_back_to_patch_progress_for_audiobook_and_podcast(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=420.0,
        duration=1800.0,
    )
    entry = await _setup_listener_and_media_source(hass)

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

    server.expire_session("sess-1")
    speaker.timeout_to_idle()
    await hass.async_block_till_done()

    assert len(server.patch_progress_calls) == 1
    assert server.patch_progress_calls[0]["item_id"] == "book-dune"
    assert server.patch_progress_calls[0]["episode_id"] is None
    assert server.patch_progress_calls[0]["body"]["currentTime"] == pytest.approx(110.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(110.0)

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-history/ep-101",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    server.expire_session("sess-2")
    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(server.patch_progress_calls) == 2
    assert server.patch_progress_calls[1]["item_id"] == "pod-history"
    assert server.patch_progress_calls[1]["episode_id"] == "ep-101"
    assert server.patch_progress_calls[1]["body"]["currentTime"] == pytest.approx(440.0)
    assert server.get_progress(GREG_API_KEY, "pod-history", "ep-101")[
        "currentTime"
    ] == pytest.approx(440.0)


async def test_podcast_episode_full_sync_pause_and_close_lifecycle(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=300.0,
        duration=1800.0,
    )
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-history/ep-101",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert speaker.seek_calls == [pytest.approx(300.0)]

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["episode_id"] == "ep-101"
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(320.0)

    freezer.tick(timedelta(seconds=5))
    speaker.pause()
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(325.0)
    assert "sess-1" in server.open_sessions

    speaker.stop()
    await hass.async_block_till_done()
    assert len(server.close_calls) == 1
    assert server.close_calls[0]["episode_id"] == "ep-101"
    assert server.close_calls[0]["body"]["currentTime"] == pytest.approx(325.0)


async def test_direct_unpause_within_tolerance_resumes_in_place(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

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

    freezer.tick(timedelta(seconds=20))
    speaker.pause()
    await hass.async_block_till_done()
    assert len(speaker.seek_calls) == 1

    server.set_progress(GREG_API_KEY, "book-dune", current_time=123.0, duration=3600.0)
    progress_reads_before = sum(
        1
        for req in server.requests
        if req.method == "GET" and req.url.path == "/api/me/progress/book-dune"
    )

    speaker.direct_unpause()
    await hass.async_block_till_done()

    progress_reads_after = sum(
        1
        for req in server.requests
        if req.method == "GET" and req.url.path == "/api/me/progress/book-dune"
    )
    assert progress_reads_after == progress_reads_before + 1
    assert len(speaker.seek_calls) == 1
    assert len(speaker.play_media_calls) == 1

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(140.0)


async def test_direct_unpause_when_remote_advanced_same_track_seeks_without_clobbering(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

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

    freezer.tick(timedelta(seconds=20))
    speaker.pause()
    await hass.async_block_till_done()
    sync_count_on_pause = len(server.sync_calls)

    server.set_progress(GREG_API_KEY, "book-dune", current_time=650.0, duration=3600.0)

    speaker.direct_unpause()
    await hass.async_block_till_done()

    assert speaker.seek_calls[-1] == pytest.approx(650.0)
    assert len(server.sync_calls) == sync_count_on_pause
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(650.0)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(670.0)


async def test_direct_unpause_when_remote_advanced_across_tracks_reloads_and_seeks(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.living_room",
        friendly_name="Living Room Cast",
        chromecast_late_seek=True,
        auto_play=True,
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
    sync_count_on_pause = len(server.sync_calls)

    server.set_progress(GREG_API_KEY, "book-dune", current_time=2750.0, duration=3600.0)

    speaker.direct_unpause()
    await hass.async_block_till_done()

    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-1/track/3"
    )
    assert speaker.seek_calls[-1] == pytest.approx(350.0)
    assert server.close_calls == []
    assert len(server.sync_calls) == sync_count_on_pause
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(2750.0)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(2770.0)


async def test_direct_unpause_podcast_episode_seeks_to_remote_position(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=300.0,
        duration=1800.0,
    )
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker("media_player.living_room", friendly_name="Living Room")

    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": speaker.entity_id,
            "media_content_id": f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-history/ep-101",
            "media_content_type": "audio/mpeg",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=10))
    speaker.pause()
    await hass.async_block_till_done()

    server.set_progress(
        GREG_API_KEY,
        "pod-history",
        episode_id="ep-101",
        current_time=900.0,
        duration=1800.0,
    )

    speaker.direct_unpause()
    await hass.async_block_till_done()

    assert speaker.seek_calls[-1] == pytest.approx(900.0)
    assert server.get_progress(GREG_API_KEY, "pod-history", "ep-101")[
        "currentTime"
    ] == pytest.approx(900.0)

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert server.sync_calls[-1]["episode_id"] == "ep-101"
    assert server.sync_calls[-1]["body"]["currentTime"] == pytest.approx(920.0)


async def test_restart_same_item_never_overwrites_remote_position_with_stale_local_position(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    server.set_progress(GREG_API_KEY, "book-dune", current_time=100.0, duration=3600.0)
    entry = await _setup_listener_and_media_source(hass)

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

    server.set_progress(GREG_API_KEY, "book-dune", current_time=1800.0, duration=3600.0)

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

    assert len(server.close_calls) == 1
    assert server.close_calls[0]["body"] == {}
    assert speaker.play_media_calls[-1]["media_content_id"] == (
        f"{DEFAULT_SERVER_URL}/public/session/sess-2/track/2"
    )
    assert speaker.seek_calls[-1] == pytest.approx(600.0)
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(1800.0)


async def test_direct_unpause_on_unseekable_speaker_degrades_to_read_only_when_remote_moved(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_sample_media(fake_abs_router)
    server = fake_abs_router.default_server
    entry = await _setup_listener_and_media_source(hass)

    hub = FakeSpeakerHub(hass)
    speaker = hub.add_speaker(
        "media_player.kitchen",
        friendly_name="Kitchen Speaker",
        unseekable=True,
    )

    with caplog.at_level(logging.WARNING, logger="custom_components.abs_ha_player"):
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

        freezer.tick(timedelta(seconds=20))
        speaker.pause()
        await hass.async_block_till_done()
        sync_count_on_pause = len(server.sync_calls)

        server.set_progress(GREG_API_KEY, "book-dune", current_time=500.0, duration=3600.0)

        speaker.direct_unpause()
        await hass.async_block_till_done()

        freezer.tick(timedelta(seconds=20))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert len(server.sync_calls) == sync_count_on_pause
    assert server.get_progress(GREG_API_KEY, "book-dune")["currentTime"] == pytest.approx(500.0)
    assert "Read-Only Playback" in caplog.text
