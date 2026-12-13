from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    AbsApiClient,
    AbsAuthError,
    AbsClientError,
    AbsConnectionError,
    AbsNotAudiobookshelfError,
)
from .const import (
    CONF_API_KEY,
    CONF_BOUND_SPEAKERS,
    CONF_ENABLED_LIBRARIES,
    CONF_SERVER_URL,
    CONF_USER_ID,
    CONF_USERNAME,
    DOMAIN,
    build_entry_title,
    build_unique_id,
    normalize_server_url,
)
from .models import AbsLibrary, AbsListenerIdentity
from .speakers import get_eligible_speakers


def _credentials_schema(default_url: str = "") -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_SERVER_URL, default=default_url): TextSelector(
                TextSelectorConfig(type=TextSelectorType.URL)
            ),
            vol.Required(CONF_API_KEY): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
    )


def _reauth_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_API_KEY): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
    )


def _libraries_and_speakers_schema(
    libraries: list[AbsLibrary],
    speakers: list[tuple[str, str]],
    *,
    default_libraries: list[str],
    default_speakers: list[str],
) -> vol.Schema:
    library_options = [SelectOptionDict(value=lib.library_id, label=lib.name) for lib in libraries]
    speaker_options = [
        SelectOptionDict(value=entity_id, label=label) for entity_id, label in speakers
    ]
    return vol.Schema(
        {
            vol.Optional(CONF_ENABLED_LIBRARIES, default=default_libraries): SelectSelector(
                SelectSelectorConfig(
                    options=library_options,
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(CONF_BOUND_SPEAKERS, default=default_speakers): SelectSelector(
                SelectSelectorConfig(
                    options=speaker_options,
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            ),
        }
    )


class AbsConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._server_url: str = ""
        self._api_key: str = ""
        self._identity: AbsListenerIdentity | None = None
        self._libraries: list[AbsLibrary] = []

    async def _validate_credentials(
        self, server_url: str, api_key: str
    ) -> tuple[AbsApiClient, AbsListenerIdentity]:
        client = AbsApiClient(async_get_clientsession(self.hass), server_url, api_key)
        await client.async_get_status()
        identity = await client.async_get_me()
        return client, identity

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        default_url = ""

        if user_input is not None:
            server_url = normalize_server_url(str(user_input[CONF_SERVER_URL]))
            api_key = str(user_input[CONF_API_KEY]).strip()
            default_url = server_url
            try:
                client, identity = await self._validate_credentials(server_url, api_key)
            except AbsNotAudiobookshelfError:
                errors["base"] = "not_audiobookshelf"
            except AbsAuthError:
                errors["base"] = "invalid_auth"
            except AbsConnectionError:
                errors["base"] = "cannot_connect"
            except AbsClientError:
                errors["base"] = "unknown"
            else:
                unique_id = build_unique_id(server_url, identity.user_id)
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()

                try:
                    libraries = await client.async_get_libraries(audio_only=True)
                except AbsAuthError:
                    errors["base"] = "invalid_auth"
                except AbsConnectionError:
                    errors["base"] = "cannot_connect"
                except AbsClientError:
                    errors["base"] = "unknown"
                else:
                    if not libraries:
                        errors["base"] = "no_audio_libraries"
                    else:
                        self._server_url = client.base_url
                        self._api_key = api_key
                        self._identity = identity
                        self._libraries = libraries
                        return await self.async_step_libraries()

        return self.async_show_form(
            step_id="user",
            data_schema=_credentials_schema(default_url),
            errors=errors,
        )

    async def async_step_libraries(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._identity is not None

        if user_input is not None:
            enabled_libraries = list(user_input.get(CONF_ENABLED_LIBRARIES, []))
            bound_speakers = list(user_input.get(CONF_BOUND_SPEAKERS, []))
            return self.async_create_entry(
                title=build_entry_title(self._identity.username, self._server_url),
                data={
                    CONF_SERVER_URL: self._server_url,
                    CONF_API_KEY: self._api_key,
                    CONF_USER_ID: self._identity.user_id,
                    CONF_USERNAME: self._identity.username,
                },
                options={
                    CONF_ENABLED_LIBRARIES: enabled_libraries,
                    CONF_BOUND_SPEAKERS: bound_speakers,
                },
            )

        eligible_speakers = get_eligible_speakers(self.hass)
        default_libraries = [lib.library_id for lib in self._libraries]
        return self.async_show_form(
            step_id="libraries",
            data_schema=_libraries_and_speakers_schema(
                self._libraries,
                eligible_speakers,
                default_libraries=default_libraries,
                default_speakers=[],
            ),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        default_url = str(entry.data[CONF_SERVER_URL])

        if user_input is not None:
            server_url = normalize_server_url(str(user_input[CONF_SERVER_URL]))
            api_key = str(user_input[CONF_API_KEY]).strip()
            default_url = server_url
            try:
                client, identity = await self._validate_credentials(server_url, api_key)
            except AbsNotAudiobookshelfError:
                errors["base"] = "not_audiobookshelf"
            except AbsAuthError:
                errors["base"] = "invalid_auth"
            except AbsConnectionError:
                errors["base"] = "cannot_connect"
            except AbsClientError:
                errors["base"] = "unknown"
            else:
                new_unique_id = build_unique_id(client.base_url, identity.user_id)
                if new_unique_id != entry.unique_id:
                    await self.async_set_unique_id(new_unique_id)
                    self._abort_if_unique_id_configured()
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=new_unique_id,
                    title=build_entry_title(identity.username, client.base_url),
                    data_updates={
                        CONF_SERVER_URL: client.base_url,
                        CONF_API_KEY: api_key,
                        CONF_USER_ID: identity.user_id,
                        CONF_USERNAME: identity.username,
                    },
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_credentials_schema(default_url),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        server_url = str(entry.data[CONF_SERVER_URL])
        errors: dict[str, str] = {}

        if user_input is not None:
            api_key = str(user_input[CONF_API_KEY]).strip()
            try:
                client, identity = await self._validate_credentials(server_url, api_key)
            except AbsNotAudiobookshelfError:
                errors["base"] = "not_audiobookshelf"
            except AbsAuthError:
                errors["base"] = "invalid_auth"
            except AbsConnectionError:
                errors["base"] = "cannot_connect"
            except AbsClientError:
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(build_unique_id(client.base_url, identity.user_id))
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_API_KEY: api_key,
                        CONF_USERNAME: identity.username,
                    },
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_reauth_schema(),
            errors=errors,
            description_placeholders={
                "username": str(entry.data.get(CONF_USERNAME, entry.title)),
                "server_url": server_url,
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AbsOptionsFlow()


class AbsOptionsFlow(OptionsFlowWithReload):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_ENABLED_LIBRARIES: list(user_input.get(CONF_ENABLED_LIBRARIES, [])),
                    CONF_BOUND_SPEAKERS: list(user_input.get(CONF_BOUND_SPEAKERS, [])),
                }
            )

        errors: dict[str, str] = {}
        entry = self.config_entry
        client = AbsApiClient(
            async_get_clientsession(self.hass),
            str(entry.data[CONF_SERVER_URL]),
            str(entry.data[CONF_API_KEY]),
        )

        libraries: list[AbsLibrary] = []
        try:
            libraries = await client.async_get_libraries(audio_only=True)
        except AbsAuthError:
            errors["base"] = "invalid_auth"
        except AbsConnectionError:
            errors["base"] = "cannot_connect"
        except AbsClientError:
            errors["base"] = "unknown"

        current_libraries = list(
            entry.options.get(
                CONF_ENABLED_LIBRARIES,
                entry.data.get(CONF_ENABLED_LIBRARIES, [lib.library_id for lib in libraries]),
            )
        )
        available_ids = {lib.library_id for lib in libraries}
        default_libraries = [lib_id for lib_id in current_libraries if lib_id in available_ids]

        current_speakers = list(
            entry.options.get(CONF_BOUND_SPEAKERS, entry.data.get(CONF_BOUND_SPEAKERS, []))
        )
        eligible_speakers = get_eligible_speakers(self.hass, include_selected=current_speakers)
        available_speakers = {entity_id for entity_id, _ in eligible_speakers}
        default_speakers = [s for s in current_speakers if s in available_speakers]

        return self.async_show_form(
            step_id="init",
            data_schema=_libraries_and_speakers_schema(
                libraries,
                eligible_speakers,
                default_libraries=default_libraries,
                default_speakers=default_speakers,
            ),
            errors=errors,
        )
