"""Config flow: point the integration at a console's RCP port."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT

from .const import DEFAULT_PORT, DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
    }
)


async def probe_console(host: str, port: int) -> str:
    """Open a connection, ask for the firmware version, and hang up.

    A TF1 answers `devinfo version` with `OK devinfo version "V4.01"`. Anything
    else, or a timeout, means this is not a console we can talk to.
    """
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=10)
    try:
        writer.write(b"devinfo version\n")
        await writer.drain()
        raw = await asyncio.wait_for(reader.readline(), timeout=5)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass
    line = raw.decode("utf-8", "replace").strip()
    if not line.startswith("OK"):
        raise ValueError(f"Unexpected reply: {line!r}")
    return line


class YamahaTFConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST]
            port = user_input[CONF_PORT]
            try:
                reply = await probe_console(host, port)
            except (OSError, asyncio.TimeoutError, ValueError) as err:
                _LOGGER.warning("Console probe failed for %s:%s: %s", host, port, err)
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(f"{host}:{port}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Yamaha TF ({host})",
                    data={CONF_HOST: host, CONF_PORT: port},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )
