from __future__ import annotations

import pytest
from homeassistant.components import media_source
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from tests.conftest import DEFAULT_SERVER_URL, GREG_API_KEY, SARAH_API_KEY
from tests.fake_abs import FakeAbsRouter

DOMAIN = "abs_ha_player"


async def test_media_source_root_flattens_for_single_listener_and_filters_libraries(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    hass.config.media_dirs = {}

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="greg (abs.example.com)",
        unique_id="abs.example.com:443:usr-greg",
        data={
            "server_url": DEFAULT_SERVER_URL,
            "api_key": GREG_API_KEY,
            "user_id": "usr-greg",
            "username": "greg",
        },
        options={"enabled_libraries": ["lib-audiobooks"], "bound_speakers": []},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    top_sources = await media_source.async_browse_media(hass, None)
    assert any(
        child.media_content_id == f"media-source://{DOMAIN}"
        for child in (top_sources.children or [])
    )

    root = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}")
    assert root.can_expand is True
    assert root.can_play is False
    children = root.children or []
    assert [child.title for child in children] == ["Continue Listening", "Audiobooks"]
    assert children[0].media_content_id == f"media-source://{DOMAIN}/continue/{entry.entry_id}"
    assert children[0].media_class == MediaClass.DIRECTORY
    assert children[0].can_expand is True
    assert children[0].can_play is False
    assert children[1].media_content_id == (
        f"media-source://{DOMAIN}/library/{entry.entry_id}/lib-audiobooks"
    )
    assert children[1].media_class == MediaClass.DIRECTORY
    assert children[1].can_expand is True
    assert children[1].can_play is False

    options_flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        options_flow["flow_id"],
        user_input={
            "enabled_libraries": ["lib-audiobooks", "lib-podcasts"],
            "bound_speakers": [],
        },
    )
    await hass.async_block_till_done()

    updated_root = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}")
    assert [child.title for child in (updated_root.children or [])] == [
        "Continue Listening",
        "Audiobooks",
        "Podcasts",
    ]


async def test_media_source_root_groups_by_listener_when_multiple_entries_loaded(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    hass.config.media_dirs = {}

    greg_entry = MockConfigEntry(
        domain=DOMAIN,
        title="greg (abs.example.com)",
        unique_id="abs.example.com:443:usr-greg",
        data={
            "server_url": DEFAULT_SERVER_URL,
            "api_key": GREG_API_KEY,
            "user_id": "usr-greg",
            "username": "greg",
        },
        options={"enabled_libraries": ["lib-podcasts"], "bound_speakers": []},
    )
    sarah_entry = MockConfigEntry(
        domain=DOMAIN,
        title="sarah (abs.example.com)",
        unique_id="abs.example.com:443:usr-sarah",
        data={
            "server_url": DEFAULT_SERVER_URL,
            "api_key": SARAH_API_KEY,
            "user_id": "usr-sarah",
            "username": "sarah",
        },
        options={"enabled_libraries": ["lib-sarah-books"], "bound_speakers": []},
    )
    greg_entry.add_to_hass(hass)
    sarah_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(greg_entry.entry_id)
    await hass.async_block_till_done()

    root = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}")
    listener_nodes = root.children or []
    assert [node.title for node in listener_nodes] == [
        "greg (abs.example.com)",
        "sarah (abs.example.com)",
    ]
    assert [node.media_content_id for node in listener_nodes] == [
        f"media-source://{DOMAIN}/listener/{greg_entry.entry_id}",
        f"media-source://{DOMAIN}/listener/{sarah_entry.entry_id}",
    ]

    greg_browse = await media_source.async_browse_media(hass, listener_nodes[0].media_content_id)
    assert [child.title for child in (greg_browse.children or [])] == [
        "Continue Listening",
        "Podcasts",
    ]

    sarah_browse = await media_source.async_browse_media(hass, listener_nodes[1].media_content_id)
    assert [child.title for child in (sarah_browse.children or [])] == [
        "Continue Listening",
        "Sarah's Audiobooks",
    ]

    assert await hass.config_entries.async_unload(sarah_entry.entry_id)
    await hass.async_block_till_done()

    flattened_root = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}")
    assert [child.title for child in (flattened_root.children or [])] == [
        "Continue Listening",
        "Podcasts",
    ]


async def test_media_source_unknown_identifier_raises_browse_error(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    hass.config.media_dirs = {}

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="greg (abs.example.com)",
        unique_id="abs.example.com:443:usr-greg",
        data={
            "server_url": DEFAULT_SERVER_URL,
            "api_key": GREG_API_KEY,
            "user_id": "usr-greg",
            "username": "greg",
        },
        options={"enabled_libraries": ["lib-audiobooks"], "bound_speakers": []},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(BrowseError):
        await media_source.async_browse_media(
            hass, f"media-source://{DOMAIN}/listener/does-not-exist"
        )
