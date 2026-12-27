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

PLATFORMS: list[Platform] = [
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
]

CONF_MIX_TARGET = "mix_target"


@dataclass
class YamahaTFRuntime:
    """Shared state for one console."""

    client: RcpClient
    #: None means the channel faders themselves. An int means "send to that Mix bus".
    mix_target: int | None = None
    target_listeners: list = field(default_factory=list)
    #: Serialises every write path: snapshot apply, undo, and the music fade.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: Five saved mixes plus their backups and the undo record.
    snapshots: object = None
    #: The PC channel fade.
    music: object = None

    def notify_target_changed(self) -> None:
        for callback in list(self.target_listeners):
            try:
                callback()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("mix target listener failed")


def async_first_runtime(hass: HomeAssistant):
    """The single console runtime, or None before setup finished."""
    for runtime in (hass.data.get(DOMAIN) or {}).values():
        return runtime
    return None


def _register_services(hass: HomeAssistant) -> None:
    """Register snapshot and fade services once per hass."""
    import voluptuous as vol
    from homeassistant.exceptions import HomeAssistantError

    from .snapshot import SLOT_IDS, SnapshotError

    if hass.services.has_service(DOMAIN, "snapshot_save"):
        return

    def _manager(call_data=None):
        runtime = async_first_runtime(hass)
        if runtime is None or runtime.snapshots is None:
            raise HomeAssistantError("Yamaha TF is not set up")
        return runtime

    async def _save(call):
        runtime = _manager()
        try:
            await runtime.snapshots.async_save(call.data["slot"])
        except SnapshotError as err:
            raise HomeAssistantError(str(err)) from err

    async def _load(call):
        runtime = _manager()
        try:
            await runtime.snapshots.async_load(call.data["slot"])
        except SnapshotError as err:
            raise HomeAssistantError(str(err)) from err

    async def _backup_load(call):
        runtime = _manager()
        try:
            await runtime.snapshots.async_backup_load(call.data["slot"])
        except SnapshotError as err:
            raise HomeAssistantError(str(err)) from err

    async def _rename(call):
        runtime = _manager()
        try:
            await runtime.snapshots.async_rename(call.data["slot"], call.data.get("label"))
        except SnapshotError as err:
            raise HomeAssistantError(str(err)) from err

    async def _undo(call):
        runtime = _manager()
        try:
            await runtime.snapshots.async_undo()
        except SnapshotError as err:
            raise HomeAssistantError(str(err)) from err

    async def _dialog(call):
        runtime = _manager()
        await runtime.snapshots.async_set_dialog(call.data.get("action", "toggle"))

    async def _music(call):
        runtime = _manager()
        if runtime.music is None:
            raise HomeAssistantError("Music fade is not ready")
        try:
            await runtime.music.async_fade(call.data["direction"], call.data.get("seconds"))
        except SnapshotError as err:
            raise HomeAssistantError(str(err)) from err

    slot_schema = vol.Schema({vol.Required("slot"): vol.In(SLOT_IDS)})
    hass.services.async_register(DOMAIN, "snapshot_save", _save, schema=slot_schema)
    hass.services.async_register(DOMAIN, "snapshot_load", _load, schema=slot_schema)
    hass.services.async_register(DOMAIN, "snapshot_backup_load", _backup_load, schema=slot_schema)
    hass.services.async_register(
        DOMAIN,
        "snapshot_rename",
        _rename,
        schema=vol.Schema(
            {
                vol.Required("slot"): vol.In(SLOT_IDS),
                vol.Optional("label", default=""): vol.Any(str, None),
            }
        ),
    )
    hass.services.async_register(DOMAIN, "undo_apply", _undo, schema=vol.Schema({}))
    hass.services.async_register(
        DOMAIN,
        "snapshot_dialog",
        _dialog,
        schema=vol.Schema(
            {vol.Optional("action", default="toggle"): vol.In(("open", "close", "toggle"))}
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "music_fade",
        _music,
        schema=vol.Schema(
            {
                vol.Required("direction"): vol.In(("in", "out")),
                vol.Optional("seconds"): vol.Coerce(float),
            }
        ),
    )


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

    # Snapshot storage has to exist before the sensor and switch platforms ask for
    # it. Nothing is written to the console here; this only reads the store.
    from .music import MusicFade
    from .snapshot import SnapshotManager

    manager = SnapshotManager(hass, runtime, entry.entry_id)
    await manager.async_initialize()
    runtime.snapshots = manager
    runtime.music = MusicFade(runtime, manager)
    from .meters import register_meters

    register_meters(hass)
    _register_services(hass)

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
