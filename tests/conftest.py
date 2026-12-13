from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest
from homeassistant.core import EVENT_HOMEASSISTANT_CLOSE, HomeAssistant

from tests.fake_abs import FakeAbsLibrary, FakeAbsMocker, FakeAbsRouter, FakeAbsServer

DEFAULT_SERVER_URL = "https://abs.example.com"
GREG_API_KEY = "abs-key-greg"
SARAH_API_KEY = "abs-key-sarah"
CUSTOM_COMPONENTS_DIR = str(Path(__file__).resolve().parent.parent / "custom_components")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> Iterator[None]:
    import custom_components

    if CUSTOM_COMPONENTS_DIR not in custom_components.__path__:
        custom_components.__path__.insert(0, CUSTOM_COMPONENTS_DIR)
    yield


@pytest.fixture
def fake_abs_server() -> FakeAbsServer:
    server = FakeAbsServer(base_url=DEFAULT_SERVER_URL)
    server.add_user(
        user_id="usr-greg",
        username="greg",
        api_key=GREG_API_KEY,
        libraries=[
            FakeAbsLibrary(
                id="lib-audiobooks",
                name="Audiobooks",
                media_type="book",
                total_duration=72000.0,
                num_audio_files=24,
            ),
            FakeAbsLibrary(
                id="lib-podcasts",
                name="Podcasts",
                media_type="podcast",
                total_duration=18000.0,
                num_audio_files=12,
            ),
            FakeAbsLibrary(
                id="lib-ebooks",
                name="E-Books",
                media_type="book",
                total_duration=0.0,
                num_audio_files=0,
                total_items=150,
            ),
        ],
    )
    server.add_user(
        user_id="usr-sarah",
        username="sarah",
        api_key=SARAH_API_KEY,
        libraries=[
            FakeAbsLibrary(
                id="lib-sarah-books",
                name="Sarah's Audiobooks",
                media_type="book",
                total_duration=36000.0,
                num_audio_files=10,
            ),
        ],
    )
    return server


@pytest.fixture
def fake_abs_router(fake_abs_server: FakeAbsServer) -> Iterator[FakeAbsRouter]:
    router = FakeAbsRouter(fake_abs_server)
    mocker = FakeAbsMocker(router)

    def create_session(hass_obj: HomeAssistant, *args: object, **kwargs: object):
        session = mocker.create_session(hass_obj.loop)

        async def close_session(event: object) -> None:
            await session.close()

        hass_obj.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, close_session)
        return session

    with mock.patch(
        "homeassistant.helpers.aiohttp_client._async_create_clientsession",
        side_effect=create_session,
    ):
        yield router
