from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AbsApiClient, AbsAuthError, AbsClientError
from .const import (
    CONF_API_KEY,
    CONF_BOUND_SPEAKERS,
    CONF_ENABLED_LIBRARIES,
    CONF_SERVER_URL,
    DOMAIN,
)
from .http import ensure_cover_proxy_view
from .models import AbsConfigEntry, AbsRuntimeData
from .playback import get_playback_coordinator

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER]


async def async_setup_entry(hass: HomeAssistant, entry: AbsConfigEntry) -> bool:
    server_url = str(entry.data[CONF_SERVER_URL])
    api_key = str(entry.data[CONF_API_KEY])
    client = AbsApiClient(async_get_clientsession(hass), server_url, api_key)

    try:
        identity = await client.async_get_me()
        all_audio_libraries = await client.async_get_libraries(audio_only=True)
    except AbsAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except AbsClientError as err:
        raise ConfigEntryNotReady(str(err)) from err

    configured_libraries = entry.options.get(
        CONF_ENABLED_LIBRARIES, entry.data.get(CONF_ENABLED_LIBRARIES)
    )
    if configured_libraries is None:
        enabled_ids = tuple(lib.library_id for lib in all_audio_libraries)
    else:
        enabled_set = set(configured_libraries)
        enabled_ids = tuple(
            lib.library_id for lib in all_audio_libraries if lib.library_id in enabled_set
        )

    enabled_set = set(enabled_ids)
    enabled_libraries = tuple(lib for lib in all_audio_libraries if lib.library_id in enabled_set)

    bound_speakers = tuple(
        entry.options.get(CONF_BOUND_SPEAKERS, entry.data.get(CONF_BOUND_SPEAKERS, ()))
    )

    ensure_cover_proxy_view(hass)
    coordinator = get_playback_coordinator(hass)
    coordinator.register_entry(entry.entry_id)
    entry.runtime_data = AbsRuntimeData(
        entry_id=entry.entry_id,
        server_url=client.base_url,
        user_id=identity.user_id,
        username=identity.username,
        client=client,
        enabled_library_ids=enabled_ids,
        libraries=enabled_libraries,
        bound_speakers=bound_speakers,
        coordinator=coordinator,
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await coordinator.async_restore_entry_sessions(entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AbsConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator = entry.runtime_data.coordinator
        await coordinator.async_close_entry_sessions(entry.entry_id)
        coordinator.unregister_entry(entry.entry_id)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: AbsConfigEntry) -> None:
    await get_playback_coordinator(hass).async_discard_entry_persisted_sessions(entry.entry_id)


def get_loaded_entries(hass: HomeAssistant) -> list[AbsConfigEntry]:
    return list(hass.config_entries.async_loaded_entries(DOMAIN))
