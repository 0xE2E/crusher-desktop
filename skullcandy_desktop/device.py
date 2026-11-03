# Skullcandy/crusher Desktop Companion — device control core.
#
# Talks to the headphones over Bluetooth LE. A steady heartbeat keeps the
# control link awake, which is what keeps the start of playback from being
# clipped on Windows.

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from bleak import BleakClient

log = logging.getLogger(__name__)

CHR_WRITE = "00001101-d102-11e1-9b23-00025b00a5a5"    # write (request)
CHR_NOTIFY = "00001102-d102-11e1-9b23-00025b00a5a5"   # notify (responses/events)

BATTERY_SVC = "0000180f-0000-1000-8000-00805f9b34fb"
BATTERY_LVL = "00002a19-0000-1000-8000-00805f9b34fb"
DEVICE_INFO_SVC = "0000180a-0000-1000-8000-00805f9b34fb"
UUID_MODEL = "00002a24-0000-1000-8000-00805f9b34fb"
UUID_SERIAL = "00002a25-0000-1000-8000-00805f9b34fb"
UUID_FWREV = "00002a26-0000-1000-8000-00805f9b34fb"

# ---------------------------------------- command frames ----------------------------------------
# Frames: [cmd0][cmd1][payload]. Responses echo the command and flag the first
# payload byte with | 0x80; trailing bytes are value/status.
#
#   read current preset : 00 0A 02 94            -> 00 0A 82 94 00 <val>
#   set preset          : 00 0A 02 14 <index>    -> 00 0A 82 14 00

PRESET_GET = bytes([0x00, 0x0A, 0x02, 0x94])


def preset_set_frame(index: int) -> bytes:
    return bytes([0x00, 0x0A, 0x02, 0x14, index & 0xFF])


@dataclass
class DeviceState:
    connected: bool = False
    model: str = ""
    serial: str = ""
    firmware: str = ""
    battery: Optional[int] = None
    preset: Optional[int] = None
    last_heartbeat: Optional[float] = None
    last_heartbeat_rtt_ms: Optional[float] = None
    error: str = ""

    def as_dict(self) -> dict:
        return {
            "connected": self.connected,
            "model": self.model,
            "serial": self.serial,
            "firmware": self.firmware,
            "battery": self.battery,
            "preset": self.preset,
            "last_heartbeat": self.last_heartbeat,
            "last_heartbeat_rtt_ms": self.last_heartbeat_rtt_ms,
            "error": self.error,
        }


class Device:
    """Bluetooth LE link to the headphones with a steady-state heartbeat."""

    def __init__(self, address: str, heartbeat_interval: float = 5.0) -> None:
        self.address = address
        self.heartbeat_interval = heartbeat_interval
        self.state = DeviceState()
        self._client: Optional[BleakClient] = None
        self._hb_task: Optional[asyncio.Task] = None
        self._running = False
        self._response: Optional[bytes] = None
        self._listeners: list[Callable[[DeviceState], Awaitable[None]]] = []

    # ------------------------------------------------------------- events --
    def on_change(self, cb: Callable[[DeviceState], Awaitable[None]]) -> None:
        self._listeners.append(cb)

    async def _announce(self) -> None:
        for cb in self._listeners:
            try:
                await cb(self.state)
            except Exception:
                log.exception("listener failed")

    # ------------------------------------------------------------ connect --
    async def connect(self) -> None:
        self._running = True
        while self._running:
            try:
                log.info("connecting to %s ...", self.address)
                self._client = BleakClient(self.address)
                await self._client.connect()
                log.info("connected (MTU=%s)", self._client.mtu_size)
                await self._setup()
                await self.refresh_static()
                self.state.connected = True
                self.state.error = ""
                await self._announce()
                self._hb_task = asyncio.create_task(self._heartbeat_loop())
                self._client.on_disconnect(lambda _c: self._spawn_reconnect())
                break
            except Exception as exc:
                log.warning("connect failed: %s; retrying in 5 s", exc)
                self.state.error = f"connect failed: {exc}"
                self.state.connected = False
                await self._announce()
                await asyncio.sleep(5)

    def _spawn_reconnect(self) -> None:
        log.warning("device disconnected")
        self.state.connected = False
        if self._hb_task:
            self._hb_task.cancel()
            self._hb_task = None
        asyncio.get_running_loop().create_task(self._announce())
        asyncio.get_running_loop().create_task(self.connect())

    async def disconnect(self) -> None:
        self._running = False
        if self._hb_task:
            self._hb_task.cancel()
            self._hb_task = None
        if self._client and self._client.is_connected:
            try:
                await self._client.disconnect()
            except Exception:
                pass
        self.state.connected = False
        await self._announce()

    # ------------------------------------------------------------- setup ---
    async def _setup(self) -> None:
        assert self._client is not None
        await self._client.start_notify(CHR_NOTIFY, self._on_race_notify)
        try:
            await self._client.start_notify(BATTERY_LVL, self._on_battery)
        except Exception:
            log.info("battery notify unavailable; reading on demand")

    async def refresh_static(self) -> None:
        assert self._client is not None
        names = {UUID_MODEL: "model", UUID_SERIAL: "serial", UUID_FWREV: "firmware"}
        svc = next((s for s in self._client.services if s.uuid == DEVICE_INFO_SVC), None)
        if svc:
            for char in svc.characteristics:
                attr = names.get(char.uuid)
                if attr:
                    try:
                        raw = await self._client.read_gatt_char(char.uuid)
                        setattr(self.state, attr, raw.decode("ascii", "replace").strip())
                    except Exception as exc:
                        log.info("read %s failed: %s", attr, exc)
        try:
            raw = await self._client.read_gatt_char(BATTERY_LVL)
            self.state.battery = raw[0] if raw else None
        except Exception:
            pass

    # ---------------------------------------------------------- handlers ---
    async def _on_race_notify(self, _char, data: bytearray) -> None:
        self._response = bytes(data)
        frame = bytes(data)
        if frame[:2] == bytes([0x00, 0x0A]) and len(frame) >= 6 and frame[3] == 0x94:
            self.state.preset = frame[5]

    async def _on_battery(self, _char, data: bytearray) -> None:
        self.state.battery = data[0] if data else None

    # --------------------------------------------------------- heartbeat ---
    async def _heartbeat_loop(self) -> None:
        while self._running:
            await self.send_heartbeat()
            await asyncio.sleep(self.heartbeat_interval)

    async def send_heartbeat(self) -> Optional[float]:
        """Send the keep-alive poll; returns round-trip ms if answered."""
        if not (self._client and self._client.is_connected):
            return None
        t0 = time.time()
        self._response = None
        try:
            await self._client.write_gatt_char(CHR_WRITE, PRESET_GET, response=True)
        except Exception as exc:
            log.warning("heartbeat write failed: %s", exc)
            return None
        deadline = t0 + 2.0
        while time.time() < deadline:
            if self._response is not None:
                rtt = (time.time() - t0) * 1000.0
                self.state.last_heartbeat = time.time()
                self.state.last_heartbeat_rtt_ms = round(rtt, 1)
                await self._announce()
                return rtt
            await asyncio.sleep(0.05)
        log.info("heartbeat: no response within 2 s")
        return None

    # ------------------------------------------------------------ command --
    async def set_preset(self, index: int) -> None:
        if not (self._client and self._client.is_connected):
            raise RuntimeError("not connected")
        await self._client.write_gatt_char(CHR_WRITE, preset_set_frame(index), response=True)
        await asyncio.sleep(0.4)          # give the headphones a beat to apply
        await self.send_heartbeat()       # refresh displayed state via read-back
