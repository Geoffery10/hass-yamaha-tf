"""Select entity: which bus the channel strips are controlling."""

from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    IN_CHANNELS,
    MAIN_TARGET_LABEL,
    MANUFACTURER,
    MIX_COUNT,
    MODEL,
    PARAM_IN_TOMIX_LEVEL,
    PARAM_IN_TOMIX_ON,
    PARAM_MIX_NAME,
    ST_IN_CHANNELS,
)
from . import YamahaTFRuntime

_LOGGER = logging.getLogger(__name__)

CONF_MIX_TARGET = "mix_target"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: YamahaTFRuntime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([YamahaTFMixTarget(runtime, entry)])


class YamahaTFMixTarget(SelectEntity):
    """Choose the bus every channel strip follows.

    Main drives the channel faders themselves. Any other option drives that
    channel's send to the chosen Mix bus, which is what the desk's own mix
    selector does.
    """

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_name = "Mix target"
    _attr_icon = "mdi:call-split"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry) -> None:
        self._runtime = runtime
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_mix_target"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model=MODEL,
        )

    async def async_added_to_hass(self) -> None:
        self._runtime.client.add_listener(self._handle_update)

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._runtime.client.connected

    @property
    def options(self) -> list[str]:
        options = [MAIN_TARGET_LABEL]
        for index in range(MIX_COUNT):
            label = self._runtime.client.get_name(PARAM_MIX_NAME, index)
            options.append(label if label else f"Aux {index + 1}")
        return options

    @property
    def current_option(self) -> str:
        if self._runtime.mix_target is None:
            return MAIN_TARGET_LABEL
        label = self._runtime.client.get_name(PARAM_MIX_NAME, self._runtime.mix_target)
        return label if label else f"Aux {self._runtime.mix_target + 1}"

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "mix_index": self._runtime.mix_target,
            "controlling": "channel faders" if self._runtime.mix_target is None else "bus sends",
        }

    async def async_select_option(self, option: str) -> None:
        if option == MAIN_TARGET_LABEL:
            target = None
        else:
            try:
                target = self.options.index(option) - 1
            except ValueError:
                _LOGGER.warning("Unknown mix target %r", option)
                return

        self._runtime.mix_target = target
        # Persist so a restart comes back on the same bus.
        self.hass.config_entries.async_update_entry(
            self._entry, options={**self._entry.options, CONF_MIX_TARGET: target}
        )

        # Ask the console for the values that now matter.
        for index in range(IN_CHANNELS):
            if target is None:
                await self._runtime.client.async_get("MIXER:Current/InCh/Fader/On", index, 0)
                await self._runtime.client.async_get("MIXER:Current/InCh/Fader/Level", index, 0)
            else:
                await self._runtime.client.async_get(PARAM_IN_TOMIX_ON, index, target)
                await self._runtime.client.async_get(PARAM_IN_TOMIX_LEVEL, index, target)
        for index in range(ST_IN_CHANNELS):
            if target is None:
                await self._runtime.client.async_get("MIXER:Current/StInCh/Fader/On", index, 0)
                await self._runtime.client.async_get("MIXER:Current/StInCh/Fader/Level", index, 0)
            else:
                await self._runtime.client.async_get("MIXER:Current/StInCh/ToMix/On", index, target)
                await self._runtime.client.async_get("MIXER:Current/StInCh/ToMix/Level", index, target)

        self._runtime.notify_target_changed()
        self.async_write_ha_state()
