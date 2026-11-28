# Keeps the headset's A2DP audio stream open so Windows never suspends it.
#
# Why: when nothing plays, Windows suspends the Bluetooth A2DP stream. When playback starts
# again, the stream has to restart and the first few hundred ms of audio are lost. Holding a
# render stream open on the headset's endpoint keeps A2DP running, so playback starts instantly.
#
# Signal: pure digital silence (all-zero samples) by default, which produces no sound at all.
# The optional "ultra-low noise" fallback is random dither at -90 dBFS, for firmware that
# might treat exact silence as idle.

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from typing import Callable, Optional

import numpy as np
import sounddevice as sd

log = logging.getLogger(__name__)

NOISE_LEVEL = 10 ** (-90 / 20)


def find_headset_output(name_hint: str = "Crusher Evo") -> Optional[int]:
    """WASAPI A2DP endpoint ('Headphones (Crusher Evo)'), never the Hands-Free one."""
    try:
        apis = sd.query_hostapis()
        for i, d in enumerate(sd.query_devices()):
            name = d["name"]
            if (d["max_output_channels"] > 0 and "WASAPI" in apis[d["hostapi"]]["name"]
                    and name_hint.lower() in name.lower() and "hands-free" not in name.lower()):
                return i
    except Exception as exc:
        log.info("device query failed: %s", exc)
    return None


class KeepAlive:
    def __init__(self, on_change: Callable[[dict], None]):
        self._on_change = on_change
        self.enabled = False
        self.noise = False
        self._hold_until = 0.0          # temporary streaming (EQ edits need the DSP loaded)
        self._stream: Optional[sd.OutputStream] = None
        self._device_name = ""
        self._since: Optional[float] = None
        self._lock = threading.Lock()
        self._rng = np.random.default_rng()
        self._wake = threading.Event()
        self._restart = False
        # All PortAudio calls happen on this one thread: PortAudio initialises COM as STA on
        # whatever thread touches it, which breaks bleak's WinRT callbacks on that thread.
        threading.Thread(target=self._watchdog, daemon=True, name="keepalive").start()

    # ------------------------------------------------------------------ API --
    def configure(self, enabled: bool, noise: bool) -> None:
        self._restart = self._restart or self.noise != noise
        self.enabled, self.noise = enabled, noise
        self._wake.set()

    def hold(self, seconds: float) -> None:
        """Stream for at least `seconds` even if keep-alive is off."""
        self._hold_until = max(self._hold_until, time.time() + seconds)
        self._wake.set()

    def status(self) -> dict:
        s = self._stream
        active = bool(s and s.active)
        return {"enabled": self.enabled, "noise": self.noise, "active": active,
                "device": self._device_name if active else "",
                "samplerate": int(s.samplerate) if active else None,
                "since": self._since if active else None,
                "temporary": active and not self.enabled}

    # ------------------------------------------------------------- internals --
    def _wanted(self) -> bool:
        return self.enabled or time.time() < self._hold_until

    def _callback(self, outdata, frames, _time, status) -> None:
        if self.noise:
            outdata[:] = self._rng.uniform(-NOISE_LEVEL, NOISE_LEVEL, outdata.shape).astype(np.float32)
        else:
            outdata.fill(0)

    def _open(self) -> None:
        idx = find_headset_output()
        if idx is None:
            # PortAudio caches the device list; refresh it so a reconnected headset shows up.
            sd._terminate()
            sd._initialize()
            idx = find_headset_output()
        if idx is None:
            return
        info = sd.query_devices(idx)
        stream = sd.OutputStream(device=idx, channels=2, dtype="float32",
                                 samplerate=info["default_samplerate"], latency="high",
                                 callback=self._callback)
        stream.start()
        self._stream, self._device_name, self._since = stream, info["name"], time.time()
        log.info("keep-alive streaming to %s", info["name"])

    def _close(self) -> None:
        with self._lock:
            if self._stream:
                try:
                    self._stream.close()
                except Exception:
                    pass
                self._stream, self._since = None, None
                log.info("keep-alive stopped")

    def _tick(self) -> None:
        before = self.status()
        with self._lock:
            alive = bool(self._stream and self._stream.active)
            if self._wanted() and not alive:
                if self._stream:                       # died (headset gone): drop it
                    try:
                        self._stream.close()
                    except Exception:
                        pass
                    self._stream = None
                try:
                    self._open()
                except Exception as exc:
                    log.info("keep-alive open failed: %s", exc)
                    self._stream = None
        if not self._wanted() and self._stream:
            self._close()
        after = self.status()
        if (before["active"], before["enabled"], before["noise"]) != (after["active"], after["enabled"], after["noise"]):
            self._on_change(after)

    def _watchdog(self) -> None:
        if sys.platform == "win32":
            ctypes.windll.ole32.CoInitializeEx(None, 0)   # COINIT_MULTITHREADED; WASAPI needs COM here
        while True:
            self._wake.wait(3)
            self._wake.clear()
            try:
                if self._restart:
                    self._restart = False
                    self._close()
                self._tick()
            except Exception:
                log.exception("keep-alive watchdog")
