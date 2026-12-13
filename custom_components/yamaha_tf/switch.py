"""Switch entities: channel on/off, or the send to the selected bus."""

from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    IN_CHANNELS,
    MANUFACTURER,
    MODEL,
    FX_RETURNS,
    PARAM_FXR_COLOR,
    PARAM_FXR_ON,
    PARAM_IN_NAME,
    PARAM_IN_ON,
    PARAM_FXR_NAME,
    PARAM_MASTER_COLOR,
    PARAM_MASTER_NAME,
    PARAM_MASTER_ON,
    PARAM_ST_NAME,
    PC_CHANNEL,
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
        # One bad entity must not take the rest of the platform down with it.
        try:
            entities.append(factory())
        except Exception:  # noqa: BLE001
            _LOGGER.exception("skipping %s", label)

    for index in range(IN_CHANNELS):
        add(lambda i=index: YamahaTFChannelSwitch(runtime, entry, i, stereo=False), f"Ch {index + 1}")
    for index in range(ST_IN_CHANNELS):
        add(lambda i=index: YamahaTFChannelSwitch(runtime, entry, i, stereo=True), f"ST {index + 1}")
    add(lambda: YamahaTFMasterSwitch(runtime, entry), "Master")
    for fx in range(FX_RETURNS):
        add(lambda i=fx: YamahaTFFxSwitch(runtime, entry, i), f"FX {fx + 1}")
    add(lambda: YamahaTFMusicSwitch(runtime, entry), "Music")
    async_add_entities(entities)


class YamahaTFMusicSwitch(SwitchEntity):
    """The playback channel (CH 16, PC) with a fade in either direction.

    Its state is the channel's own on/off, so it can never disagree with the desk:
    if someone switches PC at the console, this follows.
    """

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_name = "Music"
    _attr_icon = "mdi:music-note"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry) -> None:
        self._runtime = runtime
        self._attr_unique_id = f"{entry.entry_id}_music"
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
    def is_on(self) -> bool | None:
        value = self._runtime.client.get_cached(PARAM_IN_ON, PC_CHANNEL, 0)
        return None if value is None else bool(value)

    @property
    def extra_state_attributes(self) -> dict:
        fade = self._runtime.music
        last = self._runtime.snapshots.last_volume if self._runtime.snapshots else None
        return {
            "channel": PC_CHANNEL + 1,
            "last_volume_db": round(last / 100.0, 2) if last is not None else None,
            "fading": fade.fading if fade else None,
        }

    async def async_turn_on(self, **kwargs) -> None:
        if self._runtime.music is None:
            return
        await self._runtime.music.async_fade("in")

    async def async_turn_off(self, **kwargs) -> None:
        if self._runtime.music is None:
            return
        await self._runtime.music.async_fade("out")


class YamahaTFChannelSwitch(SwitchEntity):
    """One channel's on/off state for the currently selected target."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_icon = "mdi:microphone"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry, index: int, *, stereo: bool) -> None:
        self._runtime = runtime
        self._index = index
        self._stereo = stereo
        prefix = "st" if stereo else "ch"
        self._attr_unique_id = f"{entry.entry_id}_{prefix}{index + 1}_switch"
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
        self._remove_target_listener = None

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
            return f"{prefix} {self._index + 1} {label}{self._side}"
        return f"{prefix} {self._index + 1}{self._side}"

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
        return {"mix_target": self._runtime.mix_target, "channel": self._index + 1}

    def _param(self) -> tuple[str, int]:
        return resolve_params(self._runtime.mix_target, stereo=self._stereo, level=False)

    @property
    def is_on(self) -> bool | None:
        param, y = self._param()
        value = self._runtime.client.get_cached(param, self._index, y)
        if value is None:
            return None
        return bool(value)

    async def async_turn_on(self, **kwargs) -> None:
        await self._write(1)

    async def async_turn_off(self, **kwargs) -> None:
        await self._write(0)

    async def _write(self, value: int) -> None:
        param, y = self._param()
        await self._runtime.client.async_set(param, self._index, y, value)


class YamahaTFMasterSwitch(SwitchEntity):
    """On/off for the stereo master."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_icon = "mdi:surround-sound"
    _attr_name = "Master"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry) -> None:
        self._runtime = runtime
        self._attr_unique_id = f"{entry.entry_id}_master_switch"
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
    def is_on(self) -> bool | None:
        value = self._runtime.client.get_cached(PARAM_MASTER_ON, 0, 0)
        if value is None:
            return None
        return bool(value)

    async def async_turn_on(self, **kwargs) -> None:
        await self._runtime.client.async_set(PARAM_MASTER_ON, 0, 0, 1)

    async def async_turn_off(self, **kwargs) -> None:
        await self._runtime.client.async_set(PARAM_MASTER_ON, 0, 0, 0)


class YamahaTFFxSwitch(SwitchEntity):
    """On/off for an FX return, applied to both halves of the stereo pair."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_icon = "mdi:auto-fix"

    def __init__(self, runtime: YamahaTFRuntime, entry: ConfigEntry, fx_index: int) -> None:
        self._runtime = runtime
        self._fx = fx_index
        self._left = fx_index * 2
        self._right = self._left + 1
        self._attr_unique_id = f"{entry.entry_id}_fx{fx_index + 1}_switch"
        # Same as the level entity: use the desk's own name for the return.
        self._attr_name = runtime.client.get_name(PARAM_FXR_NAME, self._left) or f"FX {fx_index + 1}"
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
            "fx_return": self._fx + 1,
            "stereo_pair": [self._left, self._right],
            "channel_color": self._runtime.client.get_name(PARAM_FXR_COLOR, self._left),
        }

    @property
    def is_on(self) -> bool | None:
        value = self._runtime.client.get_cached(PARAM_FXR_ON, self._left, 0)
        if value is None:
            return None
        return bool(value)

    async def async_turn_on(self, **kwargs) -> None:
        await self._write(1)

    async def async_turn_off(self, **kwargs) -> None:
        await self._write(0)

    async def _write(self, value: int) -> None:
        await self._runtime.client.async_set(PARAM_FXR_ON, self._left, 0, value)
        await self._runtime.client.async_set(PARAM_FXR_ON, self._right, 0, value)
