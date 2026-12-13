"""Fade the playback channel (CH 16, PC) out and back in.

The fade is the only place in this integration that writes over time. It is started
by a person pressing a button, it is bounded to a couple of seconds, and it stops by
itself. It holds the same lock as a snapshot apply, so a fade and a load can never
interleave.

The ramp works in decibels, not in raw fader units. Raw spans -32768 to 1000 to cover
-inf to +10 dB, but everything below about -80 dB sits in a region the desk clamps
back to -32768 the moment it receives it. Ramping linearly through raw therefore hands
the desk values it silently rewrites, which looks exactly like a hand on the fader.
Staying inside -80..+10 dB keeps every step audible and every reply honest.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from . import YamahaTFRuntime
from .const import (
    LEVEL_MAX_DB,
    LEVEL_MIN_DB,
    LEVEL_MIN_RAW,
    PARAM_IN_LEVEL,
    PARAM_IN_ON,
    PC_CHANNEL,
)
from .snapshot import SnapshotError, SnapshotManager

_LOGGER = logging.getLogger(__name__)

DEFAULT_SECONDS = 1.5
MIN_SECONDS = 0.5
MAX_SECONDS = 5.0
STEPS = 30
#: The desk rounds what it echoes back, so a value counts as ours if it is within
#: this many raw units of something the ramp wrote. Anything else came from a hand.
MATCH_TOLERANCE = 150


class MusicFade:
    """Fades the PC channel and remembers the level it faded from."""

    def __init__(self, runtime: YamahaTFRuntime, manager: SnapshotManager) -> None:
        self.runtime = runtime
        self.manager = manager
        #: "in" or "out" while a fade is running, otherwise None.
        self.fading: str | None = None

    @property
    def is_on(self) -> bool | None:
        value = self.runtime.client.get_cached(PARAM_IN_ON, PC_CHANNEL, 0)
        return None if value is None else bool(value)

    async def async_fade(self, direction: str, seconds: float | None = None) -> dict[str, Any]:
        if direction not in ("in", "out"):
            raise SnapshotError("direction must be 'in' or 'out'")
        client = self.runtime.client
        if not client.connected:
            raise SnapshotError("Console is not connected")

        duration = DEFAULT_SECONDS if seconds is None else float(seconds)
        duration = max(MIN_SECONDS, min(MAX_SECONDS, duration))

        async with self.runtime.lock:
            if direction == "out":
                return await self._fade_out(duration)
            return await self._fade_in(duration)

    async def _fade_out(self, seconds: float) -> dict[str, Any]:
        client = self.runtime.client
        current = client.get_cached(PARAM_IN_LEVEL, PC_CHANNEL, 0)
        if current is None:
            raise SnapshotError("The PC channel level is not known yet")

        already_off = client.get_cached(PARAM_IN_ON, PC_CHANNEL, 0) == 0
        if already_off and current <= int(LEVEL_MIN_DB * 100) + 10:
            return {"direction": "out", "changed": False, "reason": "already off"}

        # Remember the level we are leaving from, before touching it.
        await self.manager.async_set_last_volume(current)

        self.fading = "out"
        try:
            yielded = await self._ramp(current, LEVEL_MIN_DB, seconds)
            # Off is where a fade-out was heading anyway, so it is set even if a hand
            # took over: leaving music half-up would be the worse outcome.
            await client.async_set(PARAM_IN_ON, PC_CHANNEL, 0, 0)
        finally:
            self.fading = None

        _LOGGER.info(
            "Music faded out from %.2f dB%s",
            current / 100.0,
            " (yielded to a hand)" if yielded else "",
        )
        return {"direction": "out", "changed": True, "yielded": yielded}

    async def _fade_in(self, seconds: float) -> dict[str, Any]:
        client = self.runtime.client
        target = self.manager.last_volume
        if target is None:
            target = client.get_cached(PARAM_IN_LEVEL, PC_CHANNEL, 0)
        if target is None:
            raise SnapshotError("No level to fade in to; set the PC fader first")

        target_db = max(LEVEL_MIN_DB, min(LEVEL_MAX_DB, target / 100.0))
        start = client.get_cached(PARAM_IN_LEVEL, PC_CHANNEL, 0)
        if start is None:
            start = int(LEVEL_MIN_DB * 100)

        await client.async_set(PARAM_IN_ON, PC_CHANNEL, 0, 1)

        self.fading = "in"
        try:
            yielded = await self._ramp(start, target_db, seconds)
        finally:
            self.fading = None

        _LOGGER.info(
            "Music faded in to %.2f dB%s",
            target_db,
            " (yielded to a hand)" if yielded else "",
        )
        return {"direction": "in", "changed": True, "yielded": yielded}

    async def _ramp(self, start_raw: int, end_db: float, seconds: float) -> bool:
        """Step the level in dB. Returns True if a hand took over."""
        client = self.runtime.client
        start_db = max(LEVEL_MIN_DB, min(LEVEL_MAX_DB, start_raw / 100.0))
        delay = max(0.02, seconds / STEPS)
        written: list[int] = []

        for step in range(1, STEPS + 1):
            db = start_db + (end_db - start_db) * (step / STEPS)
            raw = int(round(max(LEVEL_MIN_DB, min(LEVEL_MAX_DB, db)) * 100))

            current = client.get_cached(PARAM_IN_LEVEL, PC_CHANNEL, 0)
            if current is not None and written:
                # A late reply is always a value this ramp wrote. Anything else is a
                # hand on the fader, and a hand wins.
                if all(abs(current - value) > MATCH_TOLERANCE for value in written):
                    _LOGGER.warning(
                        "Music fade yielded: level moved to %s, which this fade did not set",
                        current,
                    )
                    return True

            await client.async_set(PARAM_IN_LEVEL, PC_CHANNEL, 0, raw)
            written.append(raw)
            await asyncio.sleep(delay)

        return False
