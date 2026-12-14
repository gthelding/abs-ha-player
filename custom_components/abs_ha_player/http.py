from __future__ import annotations

import hmac
import urllib.parse

from aiohttp import hdrs, web
from homeassistant.components.http import KEY_AUTHENTICATED, HomeAssistantView
from homeassistant.core import HomeAssistant

from .api import AbsAuthError, AbsClientError, AbsNotFoundError
from .const import DOMAIN
from .models import AbsConfigEntry

COVER_PROXY_URL = "/api/abs_ha_player/cover/{entry_id}/{item_id}"
DATA_COVER_VIEW_REGISTERED = f"{DOMAIN}_cover_view_registered"


def build_browse_thumbnail_url(entry: AbsConfigEntry, item_id: str) -> str:
    encoded_entry = urllib.parse.quote(entry.entry_id, safe="")
    encoded_item = urllib.parse.quote(item_id, safe="")
    token = urllib.parse.quote(entry.runtime_data.cover_token, safe="")
    return f"/api/abs_ha_player/cover/{encoded_entry}/{encoded_item}?token={token}"


def ensure_cover_proxy_view(hass: HomeAssistant) -> None:
    if hass.data.get(DATA_COVER_VIEW_REGISTERED):
        return
    if getattr(hass, "http", None) is None:
        return
    hass.http.register_view(AbsCoverProxyView(hass))
    hass.data[DATA_COVER_VIEW_REGISTERED] = True


class AbsCoverProxyView(HomeAssistantView):
    requires_auth = False
    url = COVER_PROXY_URL
    name = "api:abs_ha_player:cover"

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(
        self,
        request: web.Request,
        entry_id: str,
        item_id: str,
    ) -> web.Response:
        is_ha_authenticated = bool(request.get(KEY_AUTHENTICATED, False))
        loaded_entries: list[AbsConfigEntry] = list(
            self.hass.config_entries.async_loaded_entries(DOMAIN)
        )
        entry = next(
            (candidate for candidate in loaded_entries if candidate.entry_id == entry_id),
            None,
        )
        if entry is None:
            if is_ha_authenticated:
                raise web.HTTPNotFound
            if hdrs.AUTHORIZATION in request.headers:
                raise web.HTTPUnauthorized
            raise web.HTTPForbidden

        provided_token = request.query.get("token")
        token_valid = (
            isinstance(provided_token, str)
            and bool(provided_token)
            and hmac.compare_digest(provided_token, entry.runtime_data.cover_token)
        )
        if not (is_ha_authenticated or token_valid):
            if hdrs.AUTHORIZATION in request.headers:
                raise web.HTTPUnauthorized
            raise web.HTTPForbidden

        if not item_id or "/" in item_id or "\\" in item_id or item_id in (".", ".."):
            raise web.HTTPNotFound

        try:
            body, content_type = await entry.runtime_data.client.async_get_cover(item_id)
        except AbsNotFoundError as err:
            raise web.HTTPNotFound from err
        except AbsAuthError as err:
            entry.async_start_reauth(self.hass)
            raise web.HTTPBadGateway from err
        except AbsClientError as err:
            raise web.HTTPBadGateway from err

        return web.Response(
            body=body,
            content_type=content_type,
            headers={hdrs.CACHE_CONTROL: "private, max-age=3600"},
        )
