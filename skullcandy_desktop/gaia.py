# Crusher Evo control over Qualcomm GAIA v2 (BLE service 00001100-d102-11e1-9b23-00025b00a5a5).
#
# Frame: [vendor 00 0A][command id, 2B BE][payload]. Reply: same vendor, command | 0x8000,
# then a status byte (0 = OK, 1 = not supported, 5 = invalid param, 6 = bad state) and data.
# Every command used here was verified against fw 2.2.0 on 2026-11-27.
#
# EQ slots (SET/GET_EQ_CONTROL): 0 = Music, 1 = Podcast, 2 = Movie (3-6 exist, unannounced
# copies of Movie). Each slot is an 8-band parametric EQ, readable as parameter id
# [slot][band<<4 | param] only while that slot is active AND audio streams (else BAD_STATE).
#   bands 1-5: Skullcandy's signature curve, identical in every slot. Writable through id
#              [1][...] while ANY slot is active (any type, 20 Hz-20 kHz, +-12 dB, Q 0.3-8).
#   bands 6-8: what makes each mode different. Read-only (INVALID_PARAM).
# Every slot switch reloads the factory values, and nothing is saved in the headset, so the
# app re-applies the user's bands 1-5 for a mode whenever it is selected. Custom is a 4th,
# app-side mode: the Music slot with its own separately saved bands 1-5.

from __future__ import annotations

import asyncio
import logging
from collections import deque
import sys
import time
from dataclasses import dataclass, field, asdict
from typing import Callable, Optional

from bleak import BleakClient

log = logging.getLogger(__name__)

CHR_CMD = "00001101-d102-11e1-9b23-00025b00a5a5"
CHR_RSP = "00001102-d102-11e1-9b23-00025b00a5a5"
BATTERY_LVL = "00002a19-0000-1000-8000-00805f9b34fb"
DEVICE_INFO = {"model": "00002a24-0000-1000-8000-00805f9b34fb",
               "serial": "00002a25-0000-1000-8000-00805f9b34fb",
               "firmware": "00002a26-0000-1000-8000-00805f9b34fb"}

VENDOR = b"\x00\x0a"
GET_RSSI, GET_BATTERY_MV = 0x0301, 0x0302
SET_VOICE_PROMPTS, GET_VOICE_PROMPTS = 0x020A, 0x028A
SET_EQ_PRESET, GET_EQ_PRESET = 0x0214, 0x0294
SET_BASS_BOOST, GET_BASS_BOOST = 0x0215, 0x0295
SET_3D, GET_3D = 0x0216, 0x0296
SET_EQ_PARAM, GET_EQ_PARAM = 0x021A, 0x029A

STATUS_OK, STATUS_BAD_STATE = 0, 6
MODES = {"music": 0, "podcast": 1, "movie": 2, "custom": 0}
PRESET_NAMES = {0: "music", 1: "podcast", 2: "movie"}
WRITE_BANK = 1       # parameter-id bank byte that writes bands 1-5 of the active slot
BANDS = 5            # user-writable bands
FILTER_TYPES = {0: "bypass", 7: "lowpass", 8: "highpass", 10: "lowshelf", 11: "highshelf", 13: "peak"}

# Factory values, read from the device (fw 2.2.0).
SIGNATURE_BANDS = [                      # bands 1-5, shared by all slots
    {"type": 13, "freq": 600, "gain": 0.0, "q": 1.5},
    {"type": 13, "freq": 11000, "gain": 3.0, "q": 1.0},
    {"type": 13, "freq": 3000, "gain": -3.0, "q": 2.5},
    {"type": 13, "freq": 120, "gain": 0.0, "q": 3.0},
    {"type": 13, "freq": 1000, "gain": -2.0, "q": 2.0},
]


def _peq(freq: int, gain: float, q: float) -> dict:
    return {"type": 13, "freq": freq, "gain": gain, "q": q}


_HPF130 = {"type": 8, "freq": 130, "gain": 0.0, "q": 0.75}
MODE_CURVES = {                          # full 8-band curve per mode (bands 6-8 differ)
    "music": SIGNATURE_BANDS + [_peq(1000, 0.0, 0.707), _peq(2000, 0.0, 0.707), _peq(4000, 0.0, 0.707)],
    "movie": SIGNATURE_BANDS + [_peq(4000, 3.0, 0.5), _peq(2000, 0.0, 0.707), _peq(4000, 0.0, 0.707)],
    "podcast": SIGNATURE_BANDS + [_HPF130, _HPF130, _peq(4000, 0.0, 0.707)],
}

# Every switch to Custom rewrites bands 1-5 (~200 ms per changed parameter), so Custom keeps
# the signature's filter shapes and frequencies and differs mainly in gain; only the 120 Hz
# band gets a musical width.
FLAT_BANDS = [
    {"type": 13, "freq": 600, "gain": 0.0, "q": 1.5},
    {"type": 13, "freq": 11000, "gain": 0.0, "q": 1.0},
    {"type": 13, "freq": 3000, "gain": 0.0, "q": 2.5},
    {"type": 13, "freq": 120, "gain": 0.0, "q": 0.8},
    {"type": 13, "freq": 1000, "gain": 0.0, "q": 2.0},
]


class GaiaError(Exception):
    def __init__(self, cmd: int, status: int):
        super().__init__(f"command 0x{cmd:04X} failed with status {status}")
        self.cmd, self.status = cmd, status


# ------------------------------------------------------------ EQ value encoding --
def encode_band(band: dict) -> list[int]:
    """UI units -> the 4 raw 16-bit parameters [type, freq*3, gain*60, q*4096]."""
    return [int(band["type"]) & 0xFFFF,
            max(0, min(0xFFFF, round(float(band["freq"]) * 3))),
            round(max(-12.0, min(12.0, float(band["gain"]))) * 60) & 0xFFFF,
            max(1, min(0xFFFF, round(float(band["q"]) * 4096)))]


def decode_band(raw: list[int]) -> dict:
    gain = raw[2] - 0x10000 if raw[2] & 0x8000 else raw[2]
    return {"type": raw[0], "freq": round(raw[1] / 3), "gain": round(gain / 60, 1),
            "q": round(raw[3] / 4096, 3)}


def same_bank(a: list[dict], b: list[dict]) -> bool:
    return all(encode_band(x)[i] in range(encode_band(y)[i] - 3, encode_band(y)[i] + 4)
               for x, y in zip(a, b) for i in range(4)) and len(a) == len(b)


@dataclass
class HeadsetState:
    connected: bool = False
    connecting: bool = False
    address: str = ""
    model: str = ""
    serial: str = ""
    firmware: str = ""
    battery: Optional[int] = None
    battery_mv: Optional[int] = None
    rssi: Optional[int] = None
    preset: Optional[int] = None
    mode: Optional[str] = None          # music | movie | podcast | custom
    bank: Optional[list] = None         # current user-bank bands (UI units), if known
    bass_boost: Optional[bool] = None
    enhance_3d: Optional[bool] = None
    voice_prompts: Optional[bool] = None
    busy: str = ""
    error: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


class Headset:
    """Owns the BLE link: request/response matching, polling, reconnect."""

    def __init__(self, address: str, on_change: Callable[[HeadsetState], None],
                 ensure_audio: Callable[[float], None]):
        self.address = address
        self.state = HeadsetState(address=address)
        self._on_change = on_change
        self._ensure_audio = ensure_audio      # asks the keep-alive to stream for N seconds
        self._bank_verified = False            # state.bank was read on this connection
        self._client: Optional[BleakClient] = None
        self._lock = asyncio.Lock()
        self._pending: dict[int, deque[asyncio.Future]] = {}
        self._running = False
        self._task: Optional[asyncio.Task] = None

    def _emit(self) -> None:
        try:
            self._on_change(self.state)
        except Exception:
            log.exception("state listener failed")

    # ------------------------------------------------------------- transport --
    def _on_notify(self, _char, data: bytearray) -> None:
        data = bytes(data)
        if len(data) < 5 or data[:2] != VENDOR:
            return
        cmd = int.from_bytes(data[2:4], "big") & 0x7FFF
        queue = self._pending.get(cmd)
        if queue:
            fut = queue.popleft()
            if not fut.done():
                fut.set_result(data[4:])

    async def _batch(self, cmd: int, payloads: list[bytes], timeout: float = 2.0) -> list[bytes]:
        """Send commands one at a time and return each GAIA reply (status byte + data).
        Pipelining was measured to gain nothing: the headset acks a GATT write only after
        processing the command (~200 ms each), so strict request/reply keeps matching simple."""
        if not (self._client and self._client.is_connected):
            raise ConnectionError("headset not connected")
        async with self._lock:
            loop = asyncio.get_running_loop()
            queue = self._pending.setdefault(cmd, deque())
            replies = []
            try:
                for payload in payloads:
                    fut = loop.create_future()
                    queue.append(fut)
                    await self._client.write_gatt_char(CHR_CMD, VENDOR + cmd.to_bytes(2, "big") + payload,
                                                       response=True)
                    replies.append(await asyncio.wait_for(fut, timeout))
                return replies
            finally:
                queue.clear()          # a late reply must never be matched to a later request

    async def request(self, cmd: int, payload: bytes = b"", timeout: float = 2.0) -> bytes:
        """Send one command; return the data after the status byte, or raise GaiaError."""
        reply = (await self._batch(cmd, [payload], timeout))[0]
        if reply[0] != STATUS_OK:
            raise GaiaError(cmd, reply[0])
        return reply[1:]

    async def _get_flag(self, cmd: int) -> Optional[bool]:
        try:
            return bool((await self.request(cmd))[0])
        except Exception:
            return None

    # ------------------------------------------------------------ lifecycle --
    def start(self) -> None:
        self._running = True
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
        if self._client and self._client.is_connected:
            try:
                await self._client.disconnect()
            except Exception:
                pass

    async def _run(self) -> None:
        if sys.platform == "win32":
            # WinRT callbacks never arrive on a thread whose COM apartment is STA.
            from bleak.backends.winrt.util import uninitialize_sta
            uninitialize_sta()
        while self._running:
            try:
                # Bleak's own timeout covers only the radio connect; GATT setup can stall
                # (e.g. a half-open session left by a killed process), so bound the whole thing.
                try:
                    await asyncio.wait_for(self._connect(), 45)
                except (asyncio.TimeoutError, Exception):
                    await self._drop_client()
                    raise
                while self._running and self._client and self._client.is_connected:
                    await self._poll()
                    await asyncio.sleep(5)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("headset link: %r", exc)
                self.state.error = ("headset did not answer, retrying" if isinstance(exc, asyncio.TimeoutError)
                                    else str(exc) or exc.__class__.__name__)
            self.state.connected = self.state.connecting = False
            self._emit()
            await asyncio.sleep(4)

    async def _connect(self) -> None:
        self.state.connecting, self.state.error = True, ""
        self._bank_verified = False            # the headset may have been power-cycled
        self._emit()
        self._client = BleakClient(self.address, timeout=15,
                                   disconnected_callback=lambda _c: self._emit_disconnect())
        await self._client.connect()
        await self._client.start_notify(CHR_RSP, self._on_notify)
        try:
            await self._client.start_notify(BATTERY_LVL, self._on_battery)
        except Exception:
            pass
        for name, uuid in DEVICE_INFO.items():
            try:
                raw = await self._client.read_gatt_char(uuid)
                setattr(self.state, name, raw.decode("ascii", "replace").strip("\x00 "))
            except Exception:
                pass
        self.state.connected, self.state.connecting = True, False
        self._emit()                               # show "connected" before the slower reads
        self.state.bass_boost = await self._get_flag(GET_BASS_BOOST)
        self.state.enhance_3d = await self._get_flag(GET_3D)
        self.state.voice_prompts = await self._get_flag(GET_VOICE_PROMPTS)
        await self._poll()
        log.info("connected to %s (%s fw %s)", self.address, self.state.model, self.state.firmware)

    async def _drop_client(self) -> None:
        client, self._client = self._client, None
        if client:
            try:
                await asyncio.wait_for(client.disconnect(), 8)
            except Exception:
                pass

    def _emit_disconnect(self) -> None:
        self.state.connected = False
        self._emit()

    def _on_battery(self, _char, data: bytearray) -> None:
        if data:
            self.state.battery = data[0]
            self._emit()

    async def _poll(self) -> None:
        try:
            self.state.battery = (await self._client.read_gatt_char(BATTERY_LVL))[0]
        except Exception:
            pass
        try:
            self.state.battery_mv = int.from_bytes((await self.request(GET_BATTERY_MV))[:2], "big")
            rssi = (await self.request(GET_RSSI))[0]
            self.state.rssi = rssi - 256 if rssi > 127 else rssi
            preset = (await self.request(GET_EQ_PRESET))[0]
        except (GaiaError, asyncio.TimeoutError) as exc:
            log.info("poll: %s", exc)
            return
        if (preset != self.state.preset or self.state.mode is None) and not self.state.busy:
            previous, self.state.preset = self.state.preset, preset
            if previous is not None:               # switched elsewhere: the slot reloaded factory
                self._bank_is_factory()
                self.state.mode = PRESET_NAMES.get(preset, f"preset {preset}")
            else:
                await self._identify_mode()
        self._emit()

    # -------------------------------------------------------------------- EQ --
    # Every GAIA reply costs ~200 ms (the headset holds a 105 ms connection interval and refuses
    # faster ones), so only changed parameters are written. Entering slot 1 always yields the
    # factory bank, so the bank is only read when its contents are genuinely unknown (the app
    # starts while slot 1 is already active).

    async def _batch_dsp(self, cmd: int, payloads: list[bytes]) -> list[bytes]:
        """Pipelined batch that retries items refused with BAD_STATE: the DSP needs ~1.5 s
        after a bank switch (and only runs while audio streams)."""
        results: list[Optional[bytes]] = [None] * len(payloads)
        todo = list(range(len(payloads)))
        for _ in range(16):
            replies = await self._batch(cmd, [payloads[i] for i in todo])
            retry = []
            for i, reply in zip(todo, replies):
                if reply[0] == STATUS_OK:
                    results[i] = reply[1:]
                elif reply[0] == STATUS_BAD_STATE:
                    retry.append(i)
                else:
                    raise GaiaError(cmd, reply[0])
            if not retry:
                return results
            todo = retry
            await asyncio.sleep(0.25)
        raise GaiaError(cmd, STATUS_BAD_STATE)

    async def read_bank(self) -> list[dict]:
        """Bands 1-5 of the active slot (readable only under the slot's own bank id)."""
        self._ensure_audio(20)
        slot = self.state.preset or 0
        pids = [bytes([slot, (b << 4) | p]) for b in range(1, BANDS + 1) for p in range(4)]
        raw = [int.from_bytes(d[2:4], "big") for d in await self._batch_dsp(GET_EQ_PARAM, pids)]
        return [decode_band(raw[i:i + 4]) for i in range(0, len(raw), 4)]

    async def _ensure_bank_known(self) -> None:
        if not (self._bank_verified and self.state.bank):
            self.state.bank = await self.read_bank()
            self._bank_verified = True

    def _bank_is_factory(self) -> None:
        self.state.bank = [dict(b) for b in SIGNATURE_BANDS]
        self._bank_verified = True

    async def _identify_mode(self) -> None:
        """Slot was already active when we connected: bands 1-5 may hold a Custom curve."""
        name = PRESET_NAMES.get(self.state.preset, f"preset {self.state.preset}")
        try:
            await self._ensure_bank_known()
            self.state.mode = name if same_bank(self.state.bank, SIGNATURE_BANDS) else "custom"
        except Exception as exc:
            log.info("EQ unreadable: %s", exc)
            self.state.mode = self.state.mode or name

    async def write_bank(self, bands: list[dict]) -> None:
        """Write only the parameters that differ from what is in the bank now."""
        await self._ensure_bank_known()
        self._ensure_audio(20)
        current = [encode_band(b) for b in self.state.bank]
        changes = [(i, p, v) for i, band in enumerate(bands[:BANDS])
                   for p, v in enumerate(encode_band(band)) if abs(v - current[i][p]) > 1]
        if not changes:
            return
        payloads = [bytes([WRITE_BANK, ((i + 1) << 4) | p]) + v.to_bytes(2, "big") + b"\x01"
                    for i, p, v in changes]
        try:
            await self._batch_dsp(SET_EQ_PARAM, payloads)
        except Exception:
            self._bank_verified = False           # partial write: re-read before trusting state.bank
            raise
        for i, p, v in changes:
            current[i][p] = v
        self.state.bank = [decode_band(c) for c in current]

    async def set_mode(self, mode: str, bands: Optional[list] = None) -> None:
        """Switch mode and load its bands 1-5 (default: Skullcandy's signature)."""
        self.state.busy = mode
        self._emit()
        preset = MODES[mode]
        # Custom lives in the Music slot, so entering it from another slot would announce
        # "Music". Mute prompts across that switch; the announcement plays ~1 s later.
        mute = mode == "custom" and self.state.preset != preset and self.state.voice_prompts
        switched_at = time.monotonic()
        try:
            if mute:
                await self.request(SET_VOICE_PROMPTS, b"\x00")
            if self.state.preset != preset:
                await self.request(SET_EQ_PRESET, bytes([preset]))
                self.state.preset = preset
                switched_at = time.monotonic()
                self._bank_is_factory()            # every slot switch reloads factory values
            # Custom <-> Music share a slot, so the bands are always written explicitly.
            await self.write_bank(bands or SIGNATURE_BANDS)
            self.state.mode = mode
            self.state.error = ""
        except Exception as exc:
            self.state.error = f"could not switch to {mode}: {exc}"
            raise
        finally:
            if mute:     # restore in the background; nobody should wait for the announcement window
                asyncio.get_running_loop().create_task(self._restore_prompts(switched_at))
            self.state.busy = ""
            self._emit()

    async def _restore_prompts(self, switched_at: float) -> None:
        await asyncio.sleep(max(0.0, 1.6 - (time.monotonic() - switched_at)))
        try:
            await self.request(SET_VOICE_PROMPTS, b"\x01")
        except Exception as exc:
            log.warning("could not re-enable voice prompts: %s", exc)

    async def apply_bands(self, mode: str, bands: list[dict]) -> None:
        """Live EQ edit of `mode` (switches to it first if needed)."""
        if self.state.mode != mode:
            await self.set_mode(mode, bands)
            return
        await self.write_bank(bands)
        self._emit()

    # --------------------------------------------------------------- toggles --
    async def set_flag(self, name: str, on: bool) -> None:
        cmd, get = {"bass_boost": (SET_BASS_BOOST, GET_BASS_BOOST), "enhance_3d": (SET_3D, GET_3D),
                    "voice_prompts": (SET_VOICE_PROMPTS, GET_VOICE_PROMPTS)}[name]
        await self.request(cmd, bytes([1 if on else 0]))
        setattr(self.state, name, await self._get_flag(get))
        self._emit()
