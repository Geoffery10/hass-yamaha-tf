"""Fade the playback channel (CH 16, PC) out and back in.

The fade is the only place in this integration that writes over time. It is started
by a person pressing a button, it is bounded to a couple of seconds, and it stops by
itself. It holds the same lock as a snapshot apply, so a fade and a load can never
interleave.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from . import YamahaTFRuntime
from .const import LEVEL_MIN_RAW, PARAM_IN_LEVEL, PARAM_IN_ON, PC_CHANNEL
from .snapshot import SnapshotError, SnapshotManager

_LOGGER = logging.getLogger(__name__)

DEFAULT_SECONDS = 1.5
MIN_SECONDS = 0.5
MAX_SECONDS = 5.0
STEPS = 30
#: A move against the direction of travel larger than this (0.6 dB) means a hand
#: is on the fader, and the fade gets out of the way.
HAND_TOLERANCE = 60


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
        if already_off and current <= LEVEL_MIN_RAW + 10:
            return {"direction": "out", "changed": False, "reason": "already off"}

        # Remember the level we are leaving from, before touching it.
        await self.manager.async_set_last_volume(current)

        self.fading = "out"
        try:
            yielded = await self._ramp(current, LEVEL_MIN_RAW, seconds, "out")
            # Off is where a fade-out was heading anyway, so it is set even if a
            # hand took over: leaving music half-up would be the worse outcome.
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
            # First ever fade-in: aim at whatever the fader holds.
            target = client.get_cached(PARAM_IN_LEVEL, PC_CHANNEL, 0)
        if target is None:
            raise SnapshotError("No level to fade in to; set the PC fader first")

        await client.async_set(PARAM_IN_ON, PC_CHANNEL, 0, 1)
        start = client.get_cached(PARAM_IN_LEVEL, PC_CHANNEL, 0)
        if start is None:
            start = LEVEL_MIN_RAW

        self.fading = "in"
        try:
            yielded = await self._ramp(start, target, seconds, "in")
        finally:
            self.fading = None

        _LOGGER.info(
            "Music faded in to %.2f dB%s",
            target / 100.0,
            " (yielded to a hand)" if yielded else "",
        )
        return {"direction": "in", "changed": True, "yielded": yielded}

    async def _ramp(self, start: int, end: int, seconds: float, direction: str) -> bool:
        """Step the level. Returns True if a hand took over and the fade stopped."""
        client = self.runtime.client
        delay = max(0.02, seconds / STEPS)
        # Our own writes come back through the cache a step or two late, so a single
        # "expected value" comparison false-triggers on that lag. Compare against a
        # rolling window of recent targets instead: a stale read is always inside the
        # window, while a hand on the fader jumps outside it.
        recent: list[int] = [start]

        for step in range(1, STEPS + 1):
            target = int(round(start + (end - start) * (step / STEPS)))

            current = client.get_cached(PARAM_IN_LEVEL, PC_CHANNEL, 0)
            if current is not None:
                window = recent[-5:]
                if direction == "out" and current > max(window) + HAND_TOLERANCE:
                    _LOGGER.warning("Music fade yielded: level rose to %s", current)
                    return True
                if direction == "in" and current < min(window) - HAND_TOLERANCE:
                    _LOGGER.warning("Music fade yielded: level dropped to %s", current)
                    return True

            await client.async_set(PARAM_IN_LEVEL, PC_CHANNEL, 0, target)
            recent.append(target)
            await asyncio.sleep(delay)

        return False
