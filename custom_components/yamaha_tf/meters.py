"""Read-only live levels. Never create a recorder event for a meter sample."""

from collections import defaultdict

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import DOMAIN, FX_RETURNS, IN_CHANNELS, ST_IN_CHANNELS
from .rcp import INPUT_METER

SOURCES = {
    **{f"ch{i+1}_level": (INPUT_METER, i, 1) for i in range(IN_CHANNELS)},
    **{f"st{i+1}_level": ("MIXER:Current/StInCh/PreEQ", i, 1) for i in range(ST_IN_CHANNELS)},
    **{f"fx{i+1}_level": ("MIXER:Current/FxRtnCh/PostOn", i*2, 2) for i in range(FX_RETURNS)},
    "master_level": ("MIXER:Current/St/PostOn", 0, 2),
}


@callback
def register_meters(hass):
    websocket_api.async_register_command(hass, subscribe)


@websocket_api.websocket_command({
    vol.Required("type"): "yamaha_tf/meters",
    vol.Required("entities"): vol.All([cv.entity_id], vol.Length(min=1, max=32)),
})
@callback
def subscribe(hass, connection, msg):
    """Resolve by stable registry IDs, including renamed entities and multiple desks."""
    registry = er.async_get(hass)
    groups = defaultdict(dict)
    request = msg["id"]
    for entity_id in set(msg["entities"]):
        if not connection.user.permissions.check_entity(entity_id, POLICY_READ):
            connection.send_error(request, websocket_api.ERR_UNAUTHORIZED, "Read denied")
            return
        row = registry.async_get(entity_id)
        if not row or row.platform != DOMAIN or row.domain != "number":
            continue
        runtime = hass.data.get(DOMAIN, {}).get(row.config_entry_id)
        source = SOURCES.get(row.unique_id.removeprefix(f"{row.config_entry_id}_"))
        if runtime is None or source is None:
            continue
        bank, offset, width = source
        groups[runtime.client, bank][entity_id] = slice(offset, offset + width)
        # AUX outputs are console-wide, not per-input data. Restrict to full readers.
        if bank == "MIXER:Current/St/PostOn" and connection.user.permissions.access_all_entities(POLICY_READ):
            groups[runtime.client, "MIXER:Current/Mix/PostOn"][entity_id + ":aux"] = slice(20)
    if not groups:
        connection.send_error(request, websocket_api.ERR_NOT_FOUND, "No TF meters available")
        return

    def forward(routes):
        def send(frame):
            data = {key: list(frame[span]) for key, span in routes.items()}
            connection.send_message(websocket_api.event_message(request, data))
        return send

    removers = [client.subscribe_meter(bank, forward(routes))
                for (client, bank), routes in groups.items()]

    @callback
    def unsubscribe():
        for remove in removers:
            remove()

    connection.subscriptions[request] = unsubscribe
    connection.send_result(request)
