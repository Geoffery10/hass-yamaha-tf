"""Snapshot capture and apply.

A snapshot holds every value needed to reproduce a mix: each channel's on/off and
level, that channel's send level and on/off to each of the 20 mix buses, the FX
returns, the mix bus faders and the master, roughly 970 values in all.

Every value is addressed by absolute parameter name, never by the resolved
"current mix target" parameters the entities use. With a bus selected those
resolve to ToMix, and a snapshot of a send is not a snapshot of a channel.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from homeassistant.core import HomeAssistant

from . import YamahaTFRuntime
from .const import (
    FX_RETURNS,
    IN_CHANNELS,
    MIX_COUNT,
    PARAM_FXR_LEVEL,
    PARAM_FXR_ON,
    PARAM_FXR_TOMIX_LEVEL,
    PARAM_FXR_TOMIX_ON,
    PARAM_IN_LEVEL,
    PARAM_IN_ON,
    PARAM_IN_TOMIX_LEVEL,
    PARAM_IN_TOMIX_ON,
    PARAM_MASTER_LEVEL,
    PARAM_MASTER_ON,
    PARAM_MIX_LEVEL,
    PARAM_MIX_ON,
    PARAM_ST_LEVEL,
    PARAM_ST_ON,
    PARAM_ST_TOMIX_LEVEL,
    PARAM_ST_TOMIX_ON,
    ST_IN_CHANNELS,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "yamaha_tf.snapshots"
STORAGE_VERSION = 1

SLOT_IDS: tuple[str, ...] = ("speaker", "worship", "custom_1", "custom_2", "custom_3")
DEFAULT_LABELS: dict[str, str] = {
    "speaker": "Speaker",
    "worship": "Worship",
    "custom_1": "Custom 1",
    "custom_2": "Custom 2",
    "custom_3": "Custom 3",
}
MAX_LABEL_LENGTH = 24


class SnapshotError(Exception):
    """A snapshot action could not be completed."""


def snapshot_specs() -> list[tuple[str, int, int]]:
    """Every (param, x, y) a snapshot carries."""
    specs: list[tuple[str, int, int]] = []

    for x in range(IN_CHANNELS):
        specs.append((PARAM_IN_ON, x, 0))
        specs.append((PARAM_IN_LEVEL, x, 0))
        for y in range(MIX_COUNT):
            specs.append((PARAM_IN_TOMIX_ON, x, y))
            specs.append((PARAM_IN_TOMIX_LEVEL, x, y))

    for x in range(ST_IN_CHANNELS):
        specs.append((PARAM_ST_ON, x, 0))
        specs.append((PARAM_ST_LEVEL, x, 0))
        for y in range(MIX_COUNT):
            specs.append((PARAM_ST_TOMIX_ON, x, y))
            specs.append((PARAM_ST_TOMIX_LEVEL, x, y))

    for x in range(FX_RETURNS * 2):
        specs.append((PARAM_FXR_ON, x, 0))
        specs.append((PARAM_FXR_LEVEL, x, 0))
        for y in range(MIX_COUNT):
            specs.append((PARAM_FXR_TOMIX_ON, x, y))
            specs.append((PARAM_FXR_TOMIX_LEVEL, x, y))

    for x in range(MIX_COUNT):
        specs.append((PARAM_MIX_ON, x, 0))
        specs.append((PARAM_MIX_LEVEL, x, 0))

    specs.append((PARAM_MASTER_ON, 0, 0))
    specs.append((PARAM_MASTER_LEVEL, 0, 0))
    return specs


def _key(param: str, x: int, y: int) -> str:
    return f"{param} {x} {y}"


class SnapshotManager:
    """Owns the five slots, their backups, the undo record and the labels."""

    def __init__(self, hass: HomeAssistant, runtime: YamahaTFRuntime, entry_id: str) -> None:
        self.hass = hass
        self.runtime = runtime
        self.entry_id = entry_id
        self._store: Any = None
        self._listeners: list[Any] = []
        self._data: dict[str, Any] = {
            "schema_version": STORAGE_VERSION,
            "slots": {},
            "backups": {},
            "undo": None,
            "labels": dict(DEFAULT_LABELS),
            "last_volume": None,
        }

    # -- persistence -------------------------------------------------------

    async def async_initialize(self) -> None:
        from homeassistant.helpers.storage import Store

        self._store = Store(self.hass, STORAGE_VERSION, STORAGE_KEY)
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            for key in ("slots", "backups", "labels", "last_volume", "undo"):
                if key in stored:
                    self._data[key] = stored[key]
            self._data["schema_version"] = STORAGE_VERSION
            # A label that was cleared or lost falls back to the default.
            for slot in SLOT_IDS:
                if not self._data["labels"].get(slot):
                    self._data["labels"][slot] = DEFAULT_LABELS[slot]

    async def async_save_store(self) -> None:
        if self._store is not None:
            await self._store.async_save(self._data)

    # -- listeners ---------------------------------------------------------

    def add_listener(self, callback: Any) -> Any:
        self._listeners.append(callback)

        def _remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _remove

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Snapshot listener failed")

    # -- labels ------------------------------------------------------------

    def label(self, slot: str) -> str:
        return self._data["labels"].get(slot) or DEFAULT_LABELS[slot]

    async def async_rename(self, slot: str, label: str | None) -> str:
        self._check_slot(slot)
        cleaned = (label or "").strip()[:MAX_LABEL_LENGTH]
        if not cleaned:
            cleaned = DEFAULT_LABELS[slot]
        taken = {
            self.label(other).lower() for other in SLOT_IDS if other != slot
        }
        if cleaned.lower() in taken:
            raise SnapshotError(f'"{cleaned}" is already used by another slot')
        self._data["labels"][slot] = cleaned
        await self.async_save_store()
        self._notify()
        return cleaned

    # -- last volume -------------------------------------------------------

    @property
    def last_volume(self) -> int | None:
        return self._data.get("last_volume")

    async def async_set_last_volume(self, raw: int) -> None:
        self._data["last_volume"] = raw
        await self.async_save_store()

    # -- capture and apply -------------------------------------------------

    def _check_slot(self, slot: str) -> None:
        if slot not in SLOT_IDS:
            raise SnapshotError(f"Unknown slot: {slot}")

    async def async_capture(self, timeout: float = 25.0) -> dict[str, int]:
        """Read every snapshot value, asking the console for anything not cached."""
        client = self.runtime.client
        specs = snapshot_specs()
        missing = [s for s in specs if client.get_cached(s[0], s[1], s[2]) is None]

        if missing:
            _LOGGER.info("Snapshot capture: requesting %s uncached values", len(missing))
            for param, x, y in missing:
                await client.async_get(param, x, y)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if all(client.get_cached(p, x, y) is not None for p, x, y in missing):
                    break
                await asyncio.sleep(0.2)

        values: dict[str, int] = {}
        unread = 0
        for param, x, y in specs:
            cached = client.get_cached(param, x, y)
            if cached is None:
                unread += 1
                continue
            values[_key(param, x, y)] = cached

        if unread:
            raise SnapshotError(
                f"Incomplete capture: {unread} of {len(specs)} values did not come back"
            )
        return values

    async def async_apply(
        self, values: dict[str, int], *, timeout: float = 25.0
    ) -> dict[str, Any]:
        """Write only the values that differ, then check they landed."""
        client = self.runtime.client
        writes: list[tuple[str, int, int, int]] = []
        for key, target in values.items():
            try:
                param, raw_x, raw_y = key.rsplit(" ", 2)
                x, y = int(raw_x), int(raw_y)
            except ValueError:
                continue
            if client.get_cached(param, x, y) != target:
                writes.append((param, x, y, target))

        _LOGGER.info(
            "Snapshot apply: %s of %s values differ, writing those",
            len(writes),
            len(values),
        )
        for param, x, y, target in writes:
            await client.async_set(param, x, y, target)

        # Give the desks replies a moment, then confirm each write landed.
        await asyncio.sleep(min(2.0, 0.02 * len(writes) + 0.3))
        deadline = time.monotonic() + timeout
        failed = [w for w in writes if client.get_cached(w[0], w[1], w[2]) != w[3]]
        while failed and time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            failed = [w for w in writes if client.get_cached(w[0], w[1], w[2]) != w[3]]

        if failed:
            _LOGGER.error("Snapshot apply: %s values did not take", len(failed))
        return {"written": len(writes), "failed": len(failed)}

    # -- actions -----------------------------------------------------------

    async def async_save(self, slot: str) -> dict[str, Any]:
        self._check_slot(slot)
        async with self.runtime.lock:
            values = await self.async_capture()
            previous = self._data["slots"].get(slot)
            if previous:
                self._data["backups"][slot] = previous
            self._data["slots"][slot] = {
                "saved_at": time.time(),
                "values": values,
            }
            await self.async_save_store()
        self._notify()
        _LOGGER.info("Saved snapshot slot %s (%s values)", slot, len(values))
        return {"slot": slot, "values": len(values), "replaced": bool(previous)}

    async def async_load(self, slot: str) -> dict[str, Any]:
        self._check_slot(slot)
        record = self._data["slots"].get(slot)
        if not record:
            raise SnapshotError(f"The {self.label(slot)} slot is empty")

        async with self.runtime.lock:
            before = await self.async_capture()
            result = await self.async_apply(record["values"])
            self._data["undo"] = {
                "kind": "load",
                "slot": slot,
                "label": self.label(slot),
                "at": time.time(),
                "values": before,
            }
            await self.async_save_store()
        self._notify()
        _LOGGER.info("Loaded snapshot slot %s: %s", slot, result)
        return result

    async def async_backup_load(self, slot: str) -> dict[str, Any]:
        self._check_slot(slot)
        backup = self._data["backups"].get(slot)
        if not backup:
            raise SnapshotError(f"No previous contents stored for {self.label(slot)}")

        async with self.runtime.lock:
            before = await self.async_capture()
            result = await self.async_apply(backup["values"])
            self._data["undo"] = {
                "kind": "backup",
                "slot": slot,
                "label": self.label(slot),
                "at": time.time(),
                "values": before,
            }
            await self.async_save_store()
        self._notify()
        return result

    async def async_undo(self) -> dict[str, Any]:
        record = self._data.get("undo")
        if not record:
            raise SnapshotError("Nothing to undo")

        async with self.runtime.lock:
            before = await self.async_capture()
            result = await self.async_apply(record["values"])
            # Swap: what we just left becomes the thing to go back to, so pressing
            # undo twice returns to where the person started.
            self._data["undo"] = {
                "kind": "undo",
                "slot": record.get("slot"),
                "label": record.get("label"),
                "at": time.time(),
                "values": before,
            }
            await self.async_save_store()
        self._notify()
        return result

    # -- dialog flag -------------------------------------------------------
    #
    # The dashboard's Snapshot chip cannot open a modal on its own, so the chip calls
    # a service that raises this flag and the modal host card, which is always
    # mounted, draws itself. Transient by design: it is not written to the store.

    async def async_set_dialog(self, action: str = "toggle") -> bool:
        current = bool(self._data.get("dialog"))
        if action == "open":
            new_state = True
        elif action == "close":
            new_state = False
        else:
            new_state = not current
        self._data["dialog"] = new_state
        self._notify()
        return new_state

    @property
    def dialog_open(self) -> bool:
        return bool(self._data.get("dialog"))

    # -- reporting ---------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        now = time.time()
        slots = []
        for slot in SLOT_IDS:
            record = self._data["slots"].get(slot)
            slots.append(
                {
                    "id": slot,
                    "label": self.label(slot),
                    "filled": bool(record),
                    "saved_at": record["saved_at"] if record else None,
                    "age_seconds": int(now - record["saved_at"]) if record else None,
                    "values": len(record["values"]) if record else 0,
                    "has_backup": slot in self._data.get("backups", {}),
                }
            )

        undo = self._data.get("undo")
        last_volume = self.last_volume
        return {
            "slots": slots,
            "filled": sum(1 for s in slots if s["filled"]),
            "slot_count": len(SLOT_IDS),
            "undo": (
                {
                    "kind": undo["kind"],
                    "label": undo.get("label"),
                    "age_seconds": int(now - undo["at"]),
                }
                if undo
                else None
            ),
            "last_volume_db": round(last_volume / 100.0, 2) if last_volume is not None else None,
            "value_count": len(snapshot_specs()),
            # Raised by the dashboard's Snapshot chip, which cannot open a modal by
            # itself. The modal host card watches this.
            "dialog": bool(self._data.get("dialog")),
        }
