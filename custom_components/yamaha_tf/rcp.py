"""Minimal asyncio client for the Yamaha RCP text protocol.

Facts this file relies on, all verified against a TF1 running V4.01:

* Transport is a plain TCP connection to port 49280, one command per line, `\\n`
  terminated. Several commands may share one connection.
* Reads are `get <param> <x> <y>`, writes are `set <param> <x> <y> <value>`.
* Successful replies are `OK <command echoed back>`. A reply prefixed `OKm` means
  the value was accepted but modified (clamped to the parameter's range) - the
  echo carries the value the desk actually applied.
* Value replies may carry a human-readable string after the number, e.g.
  `OK set MIXER:Current/InCh/Fader/On 39 0 0 "OFF"`.
* The console pushes `NOTIFY set <param> <x> <y> <value> "display"` for changes
  made by any other client, without being asked and without subscribing. That is
  what makes live entity feedback possible.
* Failures look like `ERROR <what> <reason>`, e.g. `ERROR get WrongFormat`.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

_LOGGER = logging.getLogger(__name__)

#: Matches OK, OKm, NOTIFY, ERROR lines. Value and display are optional.
_LINE_RE = re.compile(
    r"^(?P<kind>OKm|OK|NOTIFY|ERROR)\s+"
    r"(?P<cmd>\S+)"
    r"(?:\s+(?P<param>\S+))?"
    r"(?:\s+(?P<x>-?\d+|))?"
    r"(?:\s+(?P<y>-?\d+|))?"
    r"(?:\s+(?P<value>-?\d+|))?"
    r'(?:\s+"(?P<display>[^"]*)")?'
    r"\s*$"
)


class RcpError(Exception):
    """The console rejected a command."""


@dataclass(slots=True)
class RcpMessage:
    kind: str
    cmd: str
    param: str | None = None
    x: int | None = None
    y: int | None = None
    value: int | None = None
    display: str | None = None

    @property
    def ok(self) -> bool:
        return self.kind in ("OK", "OKm")


def parse_line(line: str) -> RcpMessage | None:
    """Parse one protocol line. Returns None for blank or unparseable lines."""
    line = line.strip()
    if not line:
        return None
    match = _LINE_RE.match(line)
    if not match:
        return None

    def _int(name: str) -> int | None:
        raw = match.group(name)
        if raw is None or raw == "":
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    return RcpMessage(
        kind=match.group("kind"),
        cmd=match.group("cmd"),
        param=match.group("param"),
        x=_int("x"),
        y=_int("y"),
        value=_int("value"),
        display=match.group("display"),
    )


INPUT_METER = "MIXER:Current/InCh/PreHPF"


METER_BANKS = {
    INPUT_METER: 32,
    "MIXER:Current/StInCh/PreEQ": 4,
    "MIXER:Current/FxRtnCh/PostOn": 4,
    "MIXER:Current/St/PostOn": 2,
    "MIXER:Current/Mix/PostOn": 20,
}


def parse_meter(line: str) -> tuple[str, bytes] | None:
    """Reject unknown banks, partial frames and non-byte tokens."""
    parts = line.split()
    if len(parts) < 5 or parts[:2] != ["NOTIFY", "mtr"] or parts[3] != "level":
        return None
    bank = parts[2]
    if METER_BANKS.get(bank) != len(parts) - 4:
        return None
    if any(len(item) != 2 for item in parts[4:]):
        return None
    try:
        return bank, bytes.fromhex("".join(parts[4:]))
    except ValueError:
        return None


class RcpClient:
    """One persistent connection to one console, with a shared parameter cache."""

    def __init__(self, host: str, port: int, *, connect_timeout: float = 8.0) -> None:
        self._renewal: asyncio.TimerHandle | None = None
        self._meters: dict[str, set[Callable[[bytes], None]]] = {}
        self.host = host
        self.port = port
        self.connect_timeout = connect_timeout
        # param -> x -> y -> raw int value
        self.state: dict[str, dict[int, dict[int, int]]] = {}
        self.names: dict[tuple[str, int], str] = {}
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self._listeners: list[Callable[[], None]] = []
        self._connected = False
        self._closing = False

    # -- lifecycle ---------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def _remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _remove

    def _notify_listeners(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # noqa: BLE001 - a bad listener must not kill the loop
                _LOGGER.exception("Yamaha TF listener failed")

    def _meter_command(self, bank: str, start: bool) -> None:
        # Called on the reader's event loop. Only first/last subscribers write.
        if self._writer and self.connected and not self._writer.is_closing():
            cmd = f"mtrstart {bank} 100" if start else f"mtrstop {bank}"
            self._writer.write((cmd + "\n").encode())

    def _schedule_renewal(self) -> None:
        if self._renewal is not None:
            self._renewal.cancel()
            self._renewal = None
        # TF V4.01 expires subscriptions after 10s even on a healthy socket.
        if self.connected and any(self._meters.values()):
            self._renewal = asyncio.get_running_loop().call_later(7, self._renew_meters)

    def _renew_meters(self) -> None:
        self._renewal = None
        for bank, callbacks in self._meters.items():
            if callbacks:
                self._meter_command(bank, True)
        self._schedule_renewal()

    def subscribe_meter(self, bank: str, listener: Callable[[bytes], None]) -> Callable[[], None]:
        if bank not in METER_BANKS:
            raise ValueError("Unsupported meter bank")
        callbacks = self._meters.setdefault(bank, set())
        if not callbacks:
            self._meter_command(bank, True)
        callbacks.add(listener)
        if self._renewal is None:
            self._schedule_renewal()

        def remove() -> None:
            if listener in callbacks:
                callbacks.remove(listener)
                if not callbacks:
                    self._meter_command(bank, False)
                    if not any(self._meters.values()):
                        self._schedule_renewal()

        return remove

    async def async_start(self) -> None:
        if self._task is None or self._task.done():
            self._closing = False
            self._task = asyncio.create_task(self._run())

    async def async_stop(self) -> None:
        self._closing = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        await self._drop()

    async def _drop(self) -> None:
        self._connected = False
        self._schedule_renewal()
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:  # noqa: BLE001
                pass
        self._reader = None
        self._writer = None

    async def _run(self) -> None:
        backoff = 2
        while not self._closing:
            try:
                self._reader, self._writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port),
                    timeout=self.connect_timeout,
                )
            except (OSError, asyncio.TimeoutError) as err:
                _LOGGER.warning("Cannot reach Yamaha TF at %s:%s (%s)", self.host, self.port, err)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue

            self._connected = True
            backoff = 2
            _LOGGER.info("Connected to Yamaha TF at %s:%s", self.host, self.port)
            self._notify_listeners()
            try:
                self._renew_meters()
                await self._read_loop()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Yamaha TF read loop failed")
            finally:
                await self._drop()
                self._notify_listeners()
            if not self._closing:
                await asyncio.sleep(backoff)

    async def _read_loop(self) -> None:
        assert self._reader is not None
        changed = False
        while True:
            raw = await self._reader.readline()
            if not raw:
                _LOGGER.info("Yamaha TF closed the connection")
                return
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith("NOTIFY mtr "):
                # Keep high-rate meter traffic away from normal entity listeners.
                frame = parse_meter(line)
                if frame is not None:
                    bank, values = frame
                    for listener in tuple(self._meters.get(bank, ())):
                        try:
                            listener(values)
                        except Exception:
                            _LOGGER.exception("Meter callback failed")
                continue
            msg = parse_line(line)
            if msg is None:
                _LOGGER.debug("Unparsed RCP line: %r", line)
                continue
            if msg.kind == "ERROR":
                _LOGGER.warning("Console rejected command: %s", line)
                continue
            if msg.kind in ("OK", "OKm", "NOTIFY") and msg.param:
                if msg.cmd == "get" and msg.display is not None and msg.param.endswith(("/Name", "/Color")):
                    # Name responses, e.g. OK get MIXER:Current/InCh/Label/Name 0 0 "Lapel".
                    # These carry no numeric value, so they must be handled before the
                    # value branch below or they are dropped.
                    key = (msg.param, msg.x if msg.x is not None else 0)
                    if self.names.get(key) != msg.display:
                        self.names[key] = msg.display
                        changed = True
                if msg.value is not None and msg.x is not None and msg.y is not None:
                    bucket = self.state.setdefault(msg.param, {}).setdefault(msg.x, {})
                    if bucket.get(msg.y) != msg.value:
                        bucket[msg.y] = msg.value
                        changed = True
                if msg.value is None and msg.display is not None and msg.cmd in ("get", "set") \
                        and msg.param.endswith(("/Name", "/Color")):
                    # Some firmware sends strings with the numeric slot empty.
                    key = (msg.param, msg.x if msg.x is not None else 0)
                    if self.names.get(key) != msg.display:
                        self.names[key] = msg.display
                        changed = True
            if changed:
                changed = False
                self._notify_listeners()

    # -- transport ---------------------------------------------------------

    async def async_send(self, command: str) -> None:
        if self._writer is None:
            raise RcpError("Not connected to the console")
        self._writer.write(command.encode() + b"\n")
        try:
            await self._writer.drain()
        except (ConnectionError, OSError) as err:
            raise RcpError(f"Write failed: {err}") from err

    async def async_get(self, param: str, x: int, y: int) -> None:
        await self.async_send(f"get {param} {x} {y}")

    async def async_set(self, param: str, x: int, y: int, value: int) -> None:
        await self.async_send(f"set {param} {x} {y} {value}")

    # -- cache access ------------------------------------------------------

    def get_cached(self, param: str, x: int, y: int = 0) -> int | None:
        return self.state.get(param, {}).get(x, {}).get(y)

    def get_name(self, param: str, x: int) -> str | None:
        return self.names.get((param, x))