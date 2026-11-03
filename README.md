# Skullcandy Desktop Companion

A local desktop companion for Skullcandy Crusher headphones. It mirrors the
controls that mobile users already have — listening modes, battery status,
device info — and adds one thing desktop users have been missing: a steady
keep-alive heartbeat that keeps the control link awake so the start of
playback is never clipped.

## Why this exists

If you pair these headphones with a phone, you get an app: battery meter,
listening modes, firmware info. If you pair them with a desktop PC, you get
none of that — and on Windows the first milliseconds of audio were often cut
off at the start of playback, because the control link goes quiet between
interactions.

This project closes that gap:

- **Keep-alive heartbeat** — a lightweight poll every few seconds keeps the
  control channel awake, eliminating clipped playback start on Windows.
- **Listening modes** — switch between Movie / Music / Podcast and see the
  active mode.
- **Battery & device info** — model, firmware version, battery level.
- **Local web UI** — runs entirely on your machine (`127.0.0.1`); nothing is
  sent anywhere.

## Requirements

- Python 3.10+
- Windows (macOS/Linux support planned)
- Bluetooth LE adapter built into your machine or plugged in

> Bluetooth Classic (A2DP audio) pairing must already work through your OS.
> This app only manages the control/keep-alive side on top of it.

## Install

```bash
pip install -r requirements.txt
```

Or with pipx / editable install:

```bash
pip install .
```

## Run

Find your headphones' Bluetooth address (Windows Settings → Bluetooth →
device properties), then:

```bash
python -m skullcandy_desktop --address XX:XX:XX:XX:XX:XX
```

Options:

| Flag           | Default | Description                              |
| -------------- | ------- | ---------------------------------------- |
| `--address`    | —       | MAC address of your headphones (required)|
| `--port`       | `8088`  | Port for the local web UI                |
| `--heartbeat`  | `5.0`   | Keep-alive interval in seconds           |
| `--debug`      | off     | Verbose logging                          |

Then open <http://127.0.0.1:8088> in your browser.

The app reconnects automatically when the headphones power back on.

## How it works

The headphones expose a Bluetooth LE control service. The app connects to it
and periodically polls the current listening mode — the same cadence the
mobile apps use. That poll doubles as both a keep-alive (the fix for clipped
playback start) and a state refresh, so the UI always shows what the
headphones are actually doing.

## Roadmap

- [ ] Crusher bass slider control
- [ ] Bass boost toggle
- [ ] Custom equalizer (per-band gains — beyond the built-in presets)
- [ ] Sidetone / wear detection settings
- [ ] Multipoint (two-device) support
- [ ] System-tray app & packaging (pyinstaller)
- [ ] macOS / Linux support

## Privacy

Everything runs locally. There are no accounts, no telemetry, and no network
calls — the web UI is served from your own machine to your own browser.

## Disclaimer

This is an independent, community project and is not affiliated with or
endorsed by Skullcandy. Use is at your own risk.

## License

[MIT](LICENSE)
