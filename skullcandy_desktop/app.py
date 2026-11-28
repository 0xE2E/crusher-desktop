# Evo Companion — desktop window + tray + background service for the Crusher Evo.
#
# Threads: the main thread runs the WebView2 window (pywebview); one thread runs the asyncio
# loop that owns the BLE link; pystray runs the tray icon; KeepAlive has its own watchdog.
# Closing the window hides it to the tray so the keep-alive keeps running.

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import threading
import time
import winreg
from pathlib import Path

import webview
from PIL import Image, ImageDraw
import pystray

from .device import resolve_address, write_pin
from .gaia import BANDS, MODES, Headset, MODE_CURVES, SIGNATURE_BANDS, FLAT_BANDS, FILTER_TYPES
from .keepalive import KeepAlive

log = logging.getLogger("evo")

UI_DIR = Path(__file__).resolve().parent.parent / "ui"
DATA_DIR = Path(os.environ.get("APPDATA", Path.home())) / "EvoCompanion"
SETTINGS_FILE = DATA_DIR / "settings.json"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "EvoCompanion"

DEFAULTS = {
    "keepalive": True,
    "keepalive_noise": False,
    "start_minimized": False,
    "custom_bands": FLAT_BANDS,
    "mode_bands": {},                  # music/movie/podcast -> the user's bands 1-5
    "user_presets": {},
}


LAST_SEEN_KEYS = ("model", "serial", "firmware", "address", "battery", "mode")
_settings_lock = threading.Lock()


def load_settings() -> dict:
    try:
        s = {**DEFAULTS, **json.loads(SETTINGS_FILE.read_text("utf-8"))}
    except Exception:
        return dict(DEFAULTS)
    if len(s["custom_bands"]) != BANDS:          # saved by an older 8-band build
        s["custom_bands"] = FLAT_BANDS
    s["mode_bands"] = {k: v for k, v in s["mode_bands"].items() if len(v) == BANDS}
    s.pop("bank_cache", None)                      # written by an earlier build; no longer used
    s["user_presets"] = {k: v for k, v in s["user_presets"].items() if len(v) == BANDS}
    return s


def save_settings(s: dict) -> None:
    with _settings_lock:                       # written from both the UI and the BLE thread
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(s, indent=2), "utf-8")


def autostart_command() -> str:
    pyw = Path(sys.executable).with_name("pythonw.exe")
    launcher = Path(__file__).resolve().parent.parent / "EvoCompanion.pyw"
    return f'"{pyw}" "{launcher}" --minimized'


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def set_autostart(on: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def tray_image(active: bool) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    color = (226, 228, 232, 255) if active else (110, 112, 118, 255)
    d.arc((10, 8, 54, 52), 180, 360, fill=color, width=6)
    d.rounded_rectangle((6, 30, 20, 56), 5, fill=color)
    d.rounded_rectangle((44, 30, 58, 56), 5, fill=color)
    return img


class App:
    def __init__(self, address_arg: str | None, minimized: bool):
        self.settings = load_settings()
        self.minimized = minimized
        self.window: webview.Window | None = None
        self.quitting = False
        self.loop = asyncio.new_event_loop()
        self.headset: Headset | None = None
        self._linked = False
        self.address_arg = address_arg
        self.tray: pystray.Icon | None = None
        self.keepalive = KeepAlive(on_change=lambda _s: self.push())
        self.keepalive.configure(self.settings["keepalive"], self.settings["keepalive_noise"])
        threading.Thread(target=self._run_loop, daemon=True, name="ble").start()

    # ------------------------------------------------------------- async side --
    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.create_task(self._start_headset())
        self.loop.run_forever()

    async def _start_headset(self) -> None:
        while self.headset is None:
            try:
                addr = await resolve_address(self.address_arg)
                write_pin(addr)
                self.headset = Headset(addr, on_change=self._headset_changed,
                                       ensure_audio=self.keepalive.hold)
                self.headset.start()
            except Exception as exc:
                log.warning("%s", exc)
                self._last_error = str(exc)
                self.push()
                await asyncio.sleep(10)

    def _headset_changed(self, state) -> None:
        if state.connected and not self._linked:
            self._linked = True
            self.loop.create_task(self._restore_last_mode())
        elif not state.connected:
            self._linked = False
        self.push()

    def bands_for(self, mode: str) -> list:
        if mode == "custom":
            return self.settings["custom_bands"]
        return self.settings["mode_bands"].get(mode) or SIGNATURE_BANDS

    async def _restore_last_mode(self) -> None:
        """The headset saves nothing (every slot switch reloads factory values), so the app
        re-applies the last mode's bands whenever the link comes up. It only does so when the
        headset is still in that mode's slot, so a mode picked elsewhere (e.g. a phone) wins."""
        hs = self.headset
        for _ in range(150):                       # wait for the connect-time mode detection
            if hs.state.mode is not None or not hs.state.connected:
                break
            await asyncio.sleep(0.1)
        last = self.settings.get("last_mode")
        if hs.state.connected and last in MODES and MODES[last] == hs.state.preset:
            try:
                await hs.set_mode(last, self.bands_for(last))   # writes only what differs
            except Exception as exc:
                log.warning("could not re-apply %s: %s", last, exc)

    def _remember_seen(self, hs: dict) -> None:
        """Keep the last known headset state so the window can show it while the link comes up."""
        seen = {k: hs[k] for k in LAST_SEEN_KEYS}
        if seen != self.settings.get("last_seen"):
            self.settings["last_seen"] = seen
            save_settings(self.settings)

    def run(self, coro, timeout: float = 30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    # ------------------------------------------------------------ UI bridge --
    def snapshot(self) -> dict:
        hs = self.headset.state.as_dict() if self.headset else {"connected": False,
             "connecting": True, "error": getattr(self, "_last_error", "")}
        if hs["connected"]:
            self._remember_seen(hs)
        elif self.settings.get("last_seen"):
            hs = {**self.settings["last_seen"], **{k: v for k, v in hs.items() if v not in (None, "")},
                  "stale": True}
        return {"headset": hs, "keepalive": self.keepalive.status(), "settings": {
                    "keepalive": self.settings["keepalive"],
                    "keepalive_noise": self.settings["keepalive_noise"],
                    "start_minimized": self.settings["start_minimized"],
                    "autostart": autostart_enabled(),
                    "custom_bands": self.settings["custom_bands"],
                    "mode_bands": self.settings["mode_bands"],
                    "user_presets": self.settings["user_presets"]},
                "mode_curves": MODE_CURVES, "signature_bands": SIGNATURE_BANDS, "filter_types": FILTER_TYPES, "now": time.time()}

    def push(self) -> None:
        if self.tray:
            self.tray.icon = tray_image(self.keepalive.status()["active"])
            self.tray.update_menu()
        if self.window:
            try:
                self.window.evaluate_js(f"window.evo && window.evo.onState({json.dumps(self.snapshot())})")
            except Exception:
                pass

    # ------------------------------------------------------------ tray --------
    def start_tray(self) -> None:
        def mode_item(label, mode):
            return pystray.MenuItem(label, lambda: self.api.set_mode(mode),
                                    checked=lambda _i: bool(self.headset and self.headset.state.mode == mode),
                                    radio=True)
        menu = pystray.Menu(
            pystray.MenuItem("Open Evo Companion", lambda: self.show(), default=True),
            pystray.Menu.SEPARATOR,
            mode_item("Music", "music"), mode_item("Movie", "movie"),
            mode_item("Podcast", "podcast"), mode_item("Custom EQ", "custom"),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Keep audio awake", lambda: self.api.set_setting("keepalive", not self.settings["keepalive"]),
                             checked=lambda _i: self.settings["keepalive"]),
            pystray.MenuItem("Quit", lambda: self.quit()),
        )
        self.tray = pystray.Icon("EvoCompanion", tray_image(False), "Evo Companion", menu)
        self.tray.run_detached()

    def show(self) -> None:
        if self.window:
            self.window.show()
            self.window.restore()
            self.push()

    def quit(self) -> None:
        self.quitting = True
        self.keepalive.configure(False, self.settings["keepalive_noise"])
        if self.headset:
            try:
                self.run(self.headset.stop(), 5)
            except Exception:
                pass
        if self.tray:
            self.tray.stop()
        if self.window:
            self.window.destroy()


class Api:
    """Methods callable from JavaScript as window.pywebview.api.<name>()."""

    def __init__(self, app: App):
        self._app = app

    def _hs(self) -> Headset:
        if not (self._app.headset and self._app.headset.state.connected):
            raise RuntimeError("Headset not connected")
        return self._app.headset

    def get_state(self):
        return self._app.snapshot()

    def set_mode(self, mode: str):
        self._app.run(self._hs().set_mode(mode, self._app.bands_for(mode)))
        self._app.settings["last_mode"] = mode
        save_settings(self._app.settings)
        return self._app.snapshot()

    def apply_eq(self, mode: str, bands: list):
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}")
        if mode == "custom":
            self._app.settings["custom_bands"] = bands
        else:
            self._app.settings["mode_bands"][mode] = bands
        self._app.settings["last_mode"] = mode
        save_settings(self._app.settings)
        self._app.run(self._hs().apply_bands(mode, bands))
        return self._app.snapshot()

    def reset_mode(self, mode: str):
        """Forget the user's tuning of a mode and put Skullcandy's signature back."""
        self._app.settings["mode_bands"].pop(mode, None)
        save_settings(self._app.settings)
        if self._app.headset and self._app.headset.state.mode == mode:
            self._app.run(self._hs().apply_bands(mode, SIGNATURE_BANDS))
        return self._app.snapshot()

    def save_preset(self, name: str, bands: list):
        self._app.settings["user_presets"][name[:24]] = bands
        save_settings(self._app.settings)
        return self._app.snapshot()

    def delete_preset(self, name: str):
        self._app.settings["user_presets"].pop(name, None)
        save_settings(self._app.settings)
        return self._app.snapshot()

    def set_flag(self, name: str, on: bool):
        self._app.run(self._hs().set_flag(name, bool(on)))
        return self._app.snapshot()

    def set_setting(self, name: str, value):
        if name == "autostart":
            set_autostart(bool(value))
        elif name in ("keepalive", "keepalive_noise", "start_minimized"):
            self._app.settings[name] = bool(value)
            save_settings(self._app.settings)
            self._app.keepalive.configure(self._app.settings["keepalive"], self._app.settings["keepalive_noise"])
        self._app.push()
        return self._app.snapshot()

    def minimize(self):
        self._app.window.minimize()

    def hide(self):
        self._app.window.hide()

    def quit(self):
        threading.Thread(target=self._app.quit, daemon=True).start()


def main() -> int:
    parser = argparse.ArgumentParser(description="Evo Companion")
    parser.add_argument("--address", default=None)
    parser.add_argument("--minimized", action="store_true")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(DATA_DIR / "evo.log", encoding="utf-8"),
                                  logging.StreamHandler()])
    logging.getLogger("bleak").setLevel(logging.WARNING)

    app = App(args.address, args.minimized)
    app.api = Api(app)
    hidden = args.minimized or app.settings["start_minimized"]
    app.window = webview.create_window(
        "Evo Companion", str(UI_DIR / "index.html"), js_api=app.api, width=1240, height=820,
        min_size=(1020, 700), resizable=True, background_color="#0c0c0d", hidden=hidden)

    def on_closing():
        if app.quitting:
            return True
        app.window.hide()          # Alt+F4 also hides to tray
        return False

    app.window.events.closing += on_closing
    app.window.events.loaded += lambda: app.push()
    app.start_tray()
    webview.start(debug=args.debug)
    return 0


if __name__ == "__main__":
    sys.exit(main())
