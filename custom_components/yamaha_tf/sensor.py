"""Sensor reporting the state of the snapshot slots."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import YamahaTFRuntime
from .const import DOMAIN, MANUFACTURER, MODEL

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: YamahaTFRuntime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([YamahaTFSnapshotSensor(runtime, entry)])


class YamahaTFSnapshotSensor(SensorEntity):
    """Summarises the five slots, their ages and the undo record.

    Deliberately compact: the captured values are about a thousand numbers each, far
    too much to push into state attributes on every update. What lives here is the
    label, age and size of each slot, which is what the modal needs to draw itself.
    """

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_name = "Snapshots"
    _attr_icon = "mdi:content-save-move"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry) -> None:
        self._runtime = runtime
        self._attr_unique_id = f"{entry.entry_id}_snapshots"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model=MODEL,
        )
        self._remove_listener = None

    async def async_added_to_hass(self) -> None:
        self._remove_listener = self._runtime.snapshots.add_listener(self._handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._runtime.snapshots is not None

    @property
    def native_value(self) -> str:
        summary = self._runtime.snapshots.summary()
        return f"{summary['filled']} of {summary['slot_count']} filled"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._runtime.snapshots.summary()
