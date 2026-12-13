from __future__ import annotations

from homeassistant.const import ATTR_FRIENDLY_NAME, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, REQUIRED_SPEAKER_FEATURES


def is_own_entity(hass: HomeAssistant, entity_id: str) -> bool:
    reg_entry = er.async_get(hass).async_get(entity_id)
    return reg_entry is not None and reg_entry.platform == DOMAIN


def is_eligible_speaker(hass: HomeAssistant, entity_id: str) -> bool:
    if not entity_id.startswith("media_player."):
        return False
    if is_own_entity(hass, entity_id):
        return False
    state = hass.states.get(entity_id)
    if state is None:
        return False
    features = int(state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) or 0)
    return (features & int(REQUIRED_SPEAKER_FEATURES)) == int(REQUIRED_SPEAKER_FEATURES)


def get_eligible_speakers(
    hass: HomeAssistant,
    *,
    include_selected: list[str] | tuple[str, ...] = (),
) -> list[tuple[str, str]]:
    speakers: dict[str, str] = {}
    for state in hass.states.async_all("media_player"):
        if is_eligible_speaker(hass, state.entity_id):
            friendly_name = str(state.attributes.get(ATTR_FRIENDLY_NAME) or state.entity_id)
            speakers[state.entity_id] = friendly_name

    for entity_id in include_selected:
        if entity_id in speakers or is_own_entity(hass, entity_id):
            continue
        state = hass.states.get(entity_id)
        label = (
            str(state.attributes.get(ATTR_FRIENDLY_NAME) or entity_id)
            if state is not None
            else entity_id
        )
        speakers[entity_id] = label

    return sorted(speakers.items(), key=lambda item: (item[1].lower(), item[0]))
