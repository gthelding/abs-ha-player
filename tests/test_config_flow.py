from __future__ import annotations

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from tests.conftest import DEFAULT_SERVER_URL, GREG_API_KEY, SARAH_API_KEY
from tests.fake_abs import FakeAbsLibrary, FakeAbsRouter, FakeAbsServer
from tests.fake_speaker import (
    STANDARD_SPEAKER_FEATURES,
    TALKBACK_SPEAKER_FEATURES,
    register_fake_speaker,
)

DOMAIN = "abs_ha_player"


def _extract_select_option_values(data_schema, field_name: str) -> list[str]:
    for key, validator in data_schema.schema.items():
        if key.schema == field_name:
            options = validator.config["options"]
            return [opt["value"] if isinstance(opt, dict) else opt for opt in options]
    raise AssertionError(f"Field {field_name!r} not found in schema")


def _extract_field_default(data_schema, field_name: str):
    for key in data_schema.schema:
        if key.schema == field_name:
            return key.default() if callable(key.default) else key.default
    raise AssertionError(f"Field {field_name!r} not found in schema")


async def test_user_config_flow_discovers_audio_libraries_and_eligible_speakers(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    register_fake_speaker(
        hass,
        "media_player.living_room_cast",
        friendly_name="Living Room Cast",
        supported_features=int(STANDARD_SPEAKER_FEATURES),
    )
    register_fake_speaker(
        hass,
        "media_player.doorbell_talkback",
        friendly_name="Front Doorbell",
        supported_features=int(TALKBACK_SPEAKER_FEATURES),
    )
    register_fake_speaker(
        hass,
        "media_player.pause_only",
        friendly_name="Pause Only",
        supported_features=int(MediaPlayerEntityFeature.PAUSE),
    )
    register_fake_speaker(
        hass,
        "media_player.abs_bound_existing",
        friendly_name="Existing Bound Player",
        supported_features=int(STANDARD_SPEAKER_FEATURES),
        platform=DOMAIN,
    )

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            "server_url": f"{DEFAULT_SERVER_URL}/",
            "api_key": GREG_API_KEY,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "libraries"

    library_values = _extract_select_option_values(result["data_schema"], "enabled_libraries")
    assert library_values == ["lib-audiobooks", "lib-podcasts"]
    assert _extract_field_default(result["data_schema"], "enabled_libraries") == [
        "lib-audiobooks",
        "lib-podcasts",
    ]

    speaker_values = _extract_select_option_values(result["data_schema"], "bound_speakers")
    assert speaker_values == ["media_player.living_room_cast"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            "enabled_libraries": ["lib-audiobooks"],
            "bound_speakers": ["media_player.living_room_cast"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == "abs.example.com:443:usr-greg"
    assert entry.data["server_url"] == DEFAULT_SERVER_URL
    assert entry.data["api_key"] == GREG_API_KEY
    assert entry.data["user_id"] == "usr-greg"
    assert entry.data["username"] == "greg"
    assert entry.options["enabled_libraries"] == ["lib-audiobooks"]
    assert entry.options["bound_speakers"] == ["media_player.living_room_cast"]

    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_user_config_flow_maps_connection_non_abs_and_auth_errors(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    fake_abs_server: FakeAbsServer,
) -> None:
    non_abs_json = fake_abs_router.register(
        FakeAbsServer(base_url="https://not-abs-json.example.com", app_name="jellyfin")
    )
    assert non_abs_json.app_name == "jellyfin"

    non_abs_html = fake_abs_router.register(
        FakeAbsServer(base_url="https://not-abs-html.example.com")
    )
    non_abs_html.raw_status_body = "<html><body>Nginx</body></html>"

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_id = result["flow_id"]

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={"server_url": "https://unreachable.example.com", "api_key": GREG_API_KEY},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={
            "server_url": "https://not-abs-json.example.com",
            "api_key": GREG_API_KEY,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "not_audiobookshelf"}

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={
            "server_url": "https://not-abs-html.example.com",
            "api_key": GREG_API_KEY,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "not_audiobookshelf"}

    fake_abs_server.auth_error_status = 401
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={"server_url": DEFAULT_SERVER_URL, "api_key": "wrong-key"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    fake_abs_server.auth_error_status = 403
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={"server_url": DEFAULT_SERVER_URL, "api_key": "forbidden-key"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_config_flow_rejects_listener_with_only_ebook_libraries(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    fake_abs_server: FakeAbsServer,
) -> None:
    fake_abs_server.add_user(
        user_id="usr-ebooks-only",
        username="reader",
        api_key="abs-key-reader",
        libraries=[
            FakeAbsLibrary(
                id="lib-only-ebooks",
                name="Kindle E-Books",
                media_type="book",
                total_duration=0.0,
                num_audio_files=0,
                total_items=80,
            )
        ],
    )

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"server_url": DEFAULT_SERVER_URL, "api_key": "abs-key-reader"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "no_audio_libraries"}


async def test_multiple_listeners_on_same_server_succeed_and_duplicate_aborts(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    flow_greg = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_greg = await hass.config_entries.flow.async_configure(
        flow_greg["flow_id"],
        user_input={"server_url": DEFAULT_SERVER_URL, "api_key": GREG_API_KEY},
    )
    created_greg = await hass.config_entries.flow.async_configure(
        flow_greg["flow_id"],
        user_input={"enabled_libraries": ["lib-audiobooks"], "bound_speakers": []},
    )
    assert created_greg["type"] is FlowResultType.CREATE_ENTRY

    flow_sarah = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow_sarah = await hass.config_entries.flow.async_configure(
        flow_sarah["flow_id"],
        user_input={"server_url": DEFAULT_SERVER_URL, "api_key": SARAH_API_KEY},
    )
    created_sarah = await hass.config_entries.flow.async_configure(
        flow_sarah["flow_id"],
        user_input={"enabled_libraries": ["lib-sarah-books"], "bound_speakers": []},
    )
    assert created_sarah["type"] is FlowResultType.CREATE_ENTRY
    assert created_greg["result"].unique_id != created_sarah["result"].unique_id

    flow_dup = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    aborted = await hass.config_entries.flow.async_configure(
        flow_dup["flow_id"],
        user_input={"server_url": "https://ABS.EXAMPLE.COM:443/", "api_key": GREG_API_KEY},
    )
    assert aborted["type"] is FlowResultType.ABORT
    assert aborted["reason"] == "already_configured"


async def test_config_flow_handles_text_plain_json_and_stats_fallback(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    fake_abs_server: FakeAbsServer,
) -> None:
    fake_abs_server.text_plain_json = True
    fake_abs_server.omit_inline_stats = True

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"server_url": DEFAULT_SERVER_URL, "api_key": GREG_API_KEY},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "libraries"
    assert _extract_select_option_values(result["data_schema"], "enabled_libraries") == [
        "lib-audiobooks",
        "lib-podcasts",
    ]


async def test_options_flow_edits_libraries_and_speakers_and_reloads_entry(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    register_fake_speaker(
        hass,
        "media_player.office_speaker",
        friendly_name="Office Speaker",
        supported_features=int(STANDARD_SPEAKER_FEATURES),
    )
    register_fake_speaker(
        hass,
        "media_player.bedroom_speaker",
        friendly_name="Bedroom Speaker",
        supported_features=int(STANDARD_SPEAKER_FEATURES),
    )
    register_fake_speaker(
        hass,
        "media_player.chime",
        friendly_name="Door Chime",
        supported_features=int(TALKBACK_SPEAKER_FEATURES),
    )
    register_fake_speaker(
        hass,
        "media_player.abs_office_bound",
        friendly_name="Office Bound Player",
        supported_features=int(STANDARD_SPEAKER_FEATURES),
        platform=DOMAIN,
    )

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
        options={
            "enabled_libraries": ["lib-audiobooks"],
            "bound_speakers": ["media_player.office_speaker"],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert [lib.library_id for lib in entry.runtime_data.libraries] == ["lib-audiobooks"]
    assert entry.runtime_data.bound_speakers == ("media_player.office_speaker",)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert _extract_select_option_values(result["data_schema"], "enabled_libraries") == [
        "lib-audiobooks",
        "lib-podcasts",
    ]
    assert _extract_field_default(result["data_schema"], "enabled_libraries") == ["lib-audiobooks"]
    assert _extract_select_option_values(result["data_schema"], "bound_speakers") == [
        "media_player.bedroom_speaker",
        "media_player.office_speaker",
    ]
    assert _extract_field_default(result["data_schema"], "bound_speakers") == [
        "media_player.office_speaker"
    ]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "enabled_libraries": ["lib-audiobooks", "lib-podcasts"],
            "bound_speakers": ["media_player.bedroom_speaker"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert [lib.library_id for lib in entry.runtime_data.libraries] == [
        "lib-audiobooks",
        "lib-podcasts",
    ]
    assert entry.runtime_data.bound_speakers == ("media_player.bedroom_speaker",)


async def test_reconfigure_flow_updates_url_and_api_key_with_validation(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
) -> None:
    new_server = fake_abs_router.register(FakeAbsServer(base_url="https://abs-new.example.com"))
    new_server.add_user(
        user_id="usr-greg",
        username="greg",
        api_key="abs-key-greg-new",
        libraries=[
            FakeAbsLibrary(
                id="lib-audiobooks",
                name="Audiobooks",
                media_type="book",
                total_duration=72000.0,
                num_audio_files=24,
            )
        ],
    )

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

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    flow_id = result["flow_id"]

    bad_auth = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={
            "server_url": "https://abs-new.example.com",
            "api_key": "wrong-key",
        },
    )
    assert bad_auth["type"] is FlowResultType.FORM
    assert bad_auth["errors"] == {"base": "invalid_auth"}

    updated = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={
            "server_url": "https://abs-new.example.com/",
            "api_key": "abs-key-greg-new",
        },
    )
    assert updated["type"] is FlowResultType.ABORT
    assert updated["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == "abs-new.example.com:443:usr-greg"
    assert entry.data["server_url"] == "https://abs-new.example.com"
    assert entry.data["api_key"] == "abs-key-greg-new"
    assert entry.runtime_data.server_url == "https://abs-new.example.com"
    assert entry.options["enabled_libraries"] == ["lib-audiobooks"]


async def test_reconfigure_flow_allows_same_url_and_blocks_collision_with_other_entry(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    fake_abs_server: FakeAbsServer,
) -> None:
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
        options={"enabled_libraries": ["lib-audiobooks"], "bound_speakers": []},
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
    assert sarah_entry.state is ConfigEntryState.LOADED

    collision_flow = await greg_entry.start_reconfigure_flow(hass)
    aborted = await hass.config_entries.flow.async_configure(
        collision_flow["flow_id"],
        user_input={"server_url": DEFAULT_SERVER_URL, "api_key": SARAH_API_KEY},
    )
    assert aborted["type"] is FlowResultType.ABORT
    assert aborted["reason"] == "already_configured"

    fake_abs_server.rotate_key(GREG_API_KEY, "abs-key-greg-rotated")
    same_url_flow = await greg_entry.start_reconfigure_flow(hass)
    succeeded = await hass.config_entries.flow.async_configure(
        same_url_flow["flow_id"],
        user_input={
            "server_url": DEFAULT_SERVER_URL,
            "api_key": "abs-key-greg-rotated",
        },
    )
    assert succeeded["type"] is FlowResultType.ABORT
    assert succeeded["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert greg_entry.data["api_key"] == "abs-key-greg-rotated"
    assert greg_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("auth_status", [401, 403])
async def test_setup_auth_error_triggers_reauth_and_reauth_flow_recovers(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    fake_abs_server: FakeAbsServer,
    auth_status: int,
) -> None:
    fake_abs_server.rotate_key(GREG_API_KEY, "abs-key-greg-v2")
    fake_abs_server.auth_error_status = auth_status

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

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    reauth_flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]
    assert len(reauth_flows) == 1
    flow_id = reauth_flows[0]["flow_id"]

    invalid = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={"api_key": "still-bad"},
    )
    assert invalid["type"] is FlowResultType.FORM
    assert invalid["step_id"] == "reauth_confirm"
    assert invalid["errors"] == {"base": "invalid_auth"}

    mismatch = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={"api_key": SARAH_API_KEY},
    )
    assert mismatch["type"] is FlowResultType.ABORT
    assert mismatch["reason"] == "unique_id_mismatch"

    restarted = await entry.start_reauth_flow(hass)
    assert restarted["type"] is FlowResultType.FORM
    assert restarted["step_id"] == "reauth_confirm"

    recovered = await hass.config_entries.flow.async_configure(
        restarted["flow_id"],
        user_input={"api_key": "abs-key-greg-v2"},
    )
    assert recovered["type"] is FlowResultType.ABORT
    assert recovered["reason"] == "reauth_successful"
    await hass.async_block_till_done()

    assert entry.data["api_key"] == "abs-key-greg-v2"
    assert entry.state is ConfigEntryState.LOADED


async def test_setup_connection_error_enters_setup_retry_and_options_maps_error(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    fake_abs_server: FakeAbsServer,
) -> None:
    fake_abs_server.connection_error = True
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

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY

    options_result = await hass.config_entries.options.async_init(entry.entry_id)
    assert options_result["type"] is FlowResultType.FORM
    assert options_result["errors"] == {"base": "cannot_connect"}


async def test_options_flow_preserves_enabled_libraries_when_fetch_fails_transiently(
    hass: HomeAssistant,
    fake_abs_router: FakeAbsRouter,
    fake_abs_server: FakeAbsServer,
) -> None:
    register_fake_speaker(
        hass,
        "media_player.office_speaker",
        friendly_name="Office Speaker",
        supported_features=int(STANDARD_SPEAKER_FEATURES),
    )
    register_fake_speaker(
        hass,
        "media_player.bedroom_speaker",
        friendly_name="Bedroom Speaker",
        supported_features=int(STANDARD_SPEAKER_FEATURES),
    )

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
        options={
            "enabled_libraries": ["lib-audiobooks"],
            "bound_speakers": ["media_player.office_speaker"],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    fake_abs_server.status_overrides["/api/libraries"] = 500
    options_form = await hass.config_entries.options.async_init(entry.entry_id)
    assert options_form["type"] is FlowResultType.FORM
    assert options_form["errors"] == {"base": "unknown"}

    fake_abs_server.status_overrides.clear()
    submitted = await hass.config_entries.options.async_configure(
        options_form["flow_id"],
        user_input={
            "enabled_libraries": [],
            "bound_speakers": ["media_player.bedroom_speaker"],
        },
    )
    assert submitted["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert entry.options["enabled_libraries"] == ["lib-audiobooks"]
    assert entry.options["bound_speakers"] == ["media_player.bedroom_speaker"]
    assert [lib.library_id for lib in entry.runtime_data.libraries] == ["lib-audiobooks"]
    assert entry.runtime_data.bound_speakers == ("media_player.bedroom_speaker",)
