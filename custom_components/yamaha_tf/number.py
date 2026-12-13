"""Number entities: channel level, or the send level to the selected bus."""

from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    IN_CHANNELS,
    LEVEL_MAX_DB,
    LEVEL_MAX_RAW,
    LEVEL_MIN_DB,
    LEVEL_MIN_RAW,
    LEVEL_STEP_DB,
    MANUFACTURER,
    MODEL,
    PARAM_IN_COLOR,
    FX_RETURNS,
    PARAM_FXR_COLOR,
    PARAM_FXR_LEVEL,
    PARAM_IN_NAME,
    PARAM_FXR_NAME,
    PARAM_MASTER_COLOR,
    PARAM_MASTER_LEVEL,
    PARAM_ST_COLOR,
    PARAM_ST_NAME,
    ST_IN_CHANNELS,
    resolve_params,
)
from . import YamahaTFRuntime

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    runtime: YamahaTFRuntime = hass.data[DOMAIN][entry.entry_id]
    entities: list = []

    def add(factory, label):
        # A single misbehaving entity must not take the whole platform down with
        # it: log it, skip it, keep the other 20 strips working.
        try:
            entities.append(factory())
        except Exception:  # noqa: BLE001
            _LOGGER.exception("skipping %s", label)

    for index in range(IN_CHANNELS):
        add(lambda i=index: YamahaTFChannelLevel(runtime, entry, i, stereo=False), f"Ch {index + 1}")
    for index in range(ST_IN_CHANNELS):
        add(lambda i=index: YamahaTFChannelLevel(runtime, entry, i, stereo=True), f"ST {index + 1}")
    add(lambda: YamahaTFMasterLevel(runtime, entry), "Master")
    for fx in range(FX_RETURNS):
        add(lambda i=fx: YamahaTFFxLevel(runtime, entry, i), f"FX {fx + 1}")
    async_add_entities(entities)


class YamahaTFChannelLevel(NumberEntity):
    """One channel's level for the currently selected target, in dB."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_native_min_value = LEVEL_MIN_DB
    _attr_native_max_value = LEVEL_MAX_DB
    _attr_native_step = LEVEL_STEP_DB
    _attr_native_unit_of_measurement = "dB"
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:tune-vertical"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry, index: int, *, stereo: bool) -> None:
        self._runtime = runtime
        self._index = index
        self._stereo = stereo
        prefix = "st" if stereo else "ch"
        self._attr_unique_id = f"{entry.entry_id}_{prefix}{index + 1}_level"
        self._attr_name = self._display_name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model=MODEL,
        )
        self._remove_listener = None
        self._named = bool(
            self._runtime.client.get_name(PARAM_ST_NAME if stereo else PARAM_IN_NAME, index)
        )

    @property
    def _side(self) -> str:
        """L/R suffix for stereo channels; blank for mono inputs."""
        if not self._stereo:
            return ""
        return " L" if self._index % 2 == 0 else " R"

    @property
    def _display_name(self) -> str:
        name_param = PARAM_ST_NAME if self._stereo else PARAM_IN_NAME
        label = self._runtime.client.get_name(name_param, self._index)
        prefix = "ST" if self._stereo else "Ch"
        if label:
            # Stereo pairs share a label on the desk (StIn 1, StIn 1), which would
            # collide in entity ids, so distinguish the two halves.
            return f"{prefix} {self._index + 1} {label}{self._side} level"
        return f"{prefix} {self._index + 1}{self._side} level"

    async def async_added_to_hass(self) -> None:
        self._remove_listener = self._runtime.client.add_listener(self._handle_update)
        self._runtime.target_listeners.append(self._handle_target)

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()
        if self._handle_target in self._runtime.target_listeners:
            self._runtime.target_listeners.remove(self._handle_target)

    @callback
    def _handle_update(self) -> None:
        # Channel labels arrive asynchronously, so an entity created before its
        # label landed starts out as a bare "Ch 8". Pick the label up as soon as
        # the console reports it.
        if not self._named:
            name = self._display_name
            if name != self._attr_name:
                self._attr_name = name
            name_param = PARAM_ST_NAME if self._stereo else PARAM_IN_NAME
            self._named = bool(self._runtime.client.get_name(name_param, self._index))
        self.async_write_ha_state()

    @callback
    def _handle_target(self) -> None:
        self._attr_name = self._display_name
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._runtime.client.connected

    @property
    def extra_state_attributes(self) -> dict:
        colour_param = PARAM_ST_COLOR if self._stereo else PARAM_IN_COLOR
        return {
            "mix_target": self._runtime.mix_target,
            "channel": self._index + 1,
            # The colour the channel carries on the desk, as a name ("Blue", "Off").
            "channel_color": self._runtime.client.get_name(colour_param, self._index),
        }

    def _param(self) -> tuple[str, int]:
        return resolve_params(self._runtime.mix_target, stereo=self._stereo, level=True)

    @property
    def native_value(self) -> float | None:
        param, y = self._param()
        raw = self._runtime.client.get_cached(param, self._index, y)
        if raw is None:
            return None
        # -32768 is -inf; the slider floor stands in for silence.
        if raw <= LEVEL_MIN_RAW:
            return LEVEL_MIN_DB
        db = raw / 100.0
        return max(LEVEL_MIN_DB, min(LEVEL_MAX_DB, round(db, 2)))

    async def async_set_native_value(self, value: float) -> None:
        param, y = self._param()
        raw = LEVEL_MIN_RAW if value <= LEVEL_MIN_DB else int(round(value * 100))
        raw = max(LEVEL_MIN_RAW, min(LEVEL_MAX_RAW, raw))
        await self._runtime.client.async_set(param, self._index, y, raw)


class YamahaTFMasterLevel(NumberEntity):
    """The stereo master level.

    Deliberately ignores the selected mix target: pressing a monitor bus chip must
    not turn the master fader into a send.
    """

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_native_min_value = LEVEL_MIN_DB
    _attr_native_max_value = LEVEL_MAX_DB
    _attr_native_step = LEVEL_STEP_DB
    _attr_native_unit_of_measurement = "dB"
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:surround-sound"
    _attr_name = "Master level"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry) -> None:
        self._runtime = runtime
        self._attr_unique_id = f"{entry.entry_id}_master_level"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model=MODEL,
        )
        self._remove_listener = None

    async def async_added_to_hass(self) -> None:
        self._remove_listener = self._runtime.client.add_listener(self._handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._runtime.client.connected

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "master": True,
            "channel_color": self._runtime.client.get_name(PARAM_MASTER_COLOR, 0),
        }

    @property
    def native_value(self) -> float | None:
        raw = self._runtime.client.get_cached(PARAM_MASTER_LEVEL, 0, 0)
        if raw is None:
            return None
        if raw <= LEVEL_MIN_RAW:
            return LEVEL_MIN_DB
        return max(LEVEL_MIN_DB, min(LEVEL_MAX_DB, round(raw / 100.0, 2)))

    async def async_set_native_value(self, value: float) -> None:
        raw = LEVEL_MIN_RAW if value <= LEVEL_MIN_DB else int(round(value * 100))
        raw = max(LEVEL_MIN_RAW, min(LEVEL_MAX_RAW, raw))
        await self._runtime.client.async_set(PARAM_MASTER_LEVEL, 0, 0, raw)


class YamahaTFFxLevel(NumberEntity):
    """Level of an FX return.

    An FX return is a stereo pair on the desk (Fx1L / Fx1R), so this one entity
    drives both halves together and reports the left channel.
    """

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_native_min_value = LEVEL_MIN_DB
    _attr_native_max_value = LEVEL_MAX_DB
    _attr_native_step = LEVEL_STEP_DB
    _attr_native_unit_of_measurement = "dB"
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:auto-fix"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry, fx_index: int) -> None:
        self._runtime = runtime
        self._fx = fx_index
        self._left = fx_index * 2
        self._right = self._left + 1
        self._attr_unique_id = f"{entry.entry_id}_fx{fx_index + 1}_level"
        # Prefer the name the desk gives the return: FX 1 is "RevRtn" on a TF1,
        # and "Reverb" means far more to a volunteer than "FX 1".
        self._attr_name = f"{runtime.client.get_name(PARAM_FXR_NAME, self._left) or f'FX {fx_index + 1}'} level"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model=MODEL,
        )
        self._remove_listener = None

    @property
    def _pair(self) -> tuple[int, int]:
        return self._left, self._right

    async def async_added_to_hass(self) -> None:
        self._remove_listener = self._runtime.client.add_listener(self._handle_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._runtime.client.connected

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "fx_return": self._fx + 1,
            "stereo_pair": list(self._pair),
            "channel_color": self._runtime.client.get_name(PARAM_FXR_COLOR, self._left),
        }

    @property
    def native_value(self) -> float | None:
        raw = self._runtime.client.get_cached(PARAM_FXR_LEVEL, self._left, 0)
        if raw is None:
            return None
        if raw <= LEVEL_MIN_RAW:
            return LEVEL_MIN_DB
        return max(LEVEL_MIN_DB, min(LEVEL_MAX_DB, round(raw / 100.0, 2)))

    async def async_set_native_value(self, value: float) -> None:
        raw = LEVEL_MIN_RAW if value <= LEVEL_MIN_DB else int(round(value * 100))
        raw = max(LEVEL_MIN_RAW, min(LEVEL_MAX_RAW, raw))
        left, right = self._pair
        await self._runtime.client.async_set(PARAM_FXR_LEVEL, left, 0, raw)
        await self._runtime.client.async_set(PARAM_FXR_LEVEL, right, 0, raw)
