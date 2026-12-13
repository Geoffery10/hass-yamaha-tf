"""Setup for the Yamaha TF console integration."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant

from .const import (
    DEFAULT_PORT,
    DOMAIN,
    IN_CHANNELS,
    PARAM_IN_COLOR,
    PARAM_IN_LEVEL,
    PARAM_IN_NAME,
    PARAM_IN_ON,
    PARAM_IN_TOMIX_LEVEL,
    FX_RETURNS,
    PARAM_FXR_COLOR,
    PARAM_FXR_LEVEL,
    PARAM_FXR_NAME,
    PARAM_FXR_ON,
    PARAM_IN_TOMIX_ON,
    PARAM_MASTER_COLOR,
    PARAM_MASTER_LEVEL,
    PARAM_MASTER_NAME,
    PARAM_MASTER_ON,
    PARAM_ST_COLOR,
    PARAM_ST_LEVEL,
    PARAM_ST_NAME,
    PARAM_ST_ON,
    PARAM_ST_TOMIX_LEVEL,
    PARAM_ST_TOMIX_ON,
    ST_IN_CHANNELS,
)
from .rcp import RcpClient

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SWITCH, Platform.NUMBER, Platform.SELECT]

CONF_MIX_TARGET = "mix_target"


@dataclass
class YamahaTFRuntime:
    """Shared state for one console."""

    client: RcpClient
    #: None means the channel faders themselves. An int means "send to that Mix bus".
    mix_target: int | None = None
    target_listeners: list = field(default_factory=list)

    def notify_target_changed(self) -> None:
        for callback in list(self.target_listeners):
            try:
                callback()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("mix target listener failed")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    host = entry.data[CONF_HOST]
    port = entry.data.get(CONF_PORT, DEFAULT_PORT)

    client = RcpClient(host, port)
    await client.async_start()

    stored = entry.options.get(CONF_MIX_TARGET)
    runtime = YamahaTFRuntime(client=client, mix_target=stored)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime

    # Give the socket a moment, then ask for the things entities need so the first
    # state they render is real rather than "unknown".
    for _ in range(20):
        if client.connected:
            break
        await asyncio.sleep(0.25)

    if client.connected:
        await _prime(client, runtime)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # No update listener on purpose: the mix-target select persists its choice into
    # entry.options, and an update listener would reload the whole integration
    # (dropping the TCP connection) every time someone changes bus.
    return True


async def _prime(client: RcpClient, runtime: YamahaTFRuntime) -> None:
    """Ask the console for everything the entities display."""
    for i in range(IN_CHANNELS):
        await client.async_get(PARAM_IN_NAME, i, 0)
        await client.async_get(PARAM_IN_COLOR, i, 0)
        await client.async_get(PARAM_IN_ON, i, 0)
        await client.async_get(PARAM_IN_LEVEL, i, 0)
    for i in range(ST_IN_CHANNELS):
        await client.async_get(PARAM_ST_NAME, i, 0)
        await client.async_get(PARAM_ST_COLOR, i, 0)
        await client.async_get(PARAM_ST_ON, i, 0)
        await client.async_get(PARAM_ST_LEVEL, i, 0)
    await client.async_get(PARAM_MASTER_NAME, 0, 0)
    await client.async_get(PARAM_MASTER_COLOR, 0, 0)
    await client.async_get(PARAM_MASTER_ON, 0, 0)
    await client.async_get(PARAM_MASTER_LEVEL, 0, 0)
    # FX returns are stereo pairs: L and R per effect.
    for i in range(FX_RETURNS * 2):
        await client.async_get(PARAM_FXR_NAME, i, 0)
        await client.async_get(PARAM_FXR_COLOR, i, 0)
        await client.async_get(PARAM_FXR_ON, i, 0)
        await client.async_get(PARAM_FXR_LEVEL, i, 0)
    # Give the replies a moment so entities are created already knowing the
    # console's channel labels.
    await asyncio.sleep(0.8)
    if runtime.mix_target is not None:
        for i in range(IN_CHANNELS):
            await client.async_get(PARAM_IN_TOMIX_ON, i, runtime.mix_target)
            await client.async_get(PARAM_IN_TOMIX_LEVEL, i, runtime.mix_target)
        for i in range(ST_IN_CHANNELS):
            await client.async_get(PARAM_ST_TOMIX_ON, i, runtime.mix_target)
            await client.async_get(PARAM_ST_TOMIX_LEVEL, i, runtime.mix_target)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        runtime: YamahaTFRuntime = hass.data[DOMAIN].pop(entry.entry_id)
        await runtime.client.async_stop()
    return unload_ok
