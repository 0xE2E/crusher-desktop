# Evo Companion: a Windows app for the Skullcandy Crusher Evo

An unofficial **Skullcandy Crusher Evo app for Windows PC**: a full **parametric equalizer**
for every sound mode, a custom 4th EQ mode, battery level, and a fix for **Bluetooth audio
cutting off at the start of playback** on Windows 10 and 11.

![Evo Companion: Custom mode with the 5-band parametric equalizer](assets/screenshots/custom.png)

It does three things the phone app doesn't:

- **Fixes clipped audio on Windows.** When nothing is playing, Windows lets the Bluetooth
  audio stream go to sleep, so the first moments of the next sound get cut off. Evo Companion
  keeps the stream awake with pure digital silence (all-zero samples, so you hear nothing),
  and every sound starts on time.
- **Real equalizer control.** Every mode (Music, Movie, Podcast) gets a fully parametric
  5-band EQ: filter shape, frequency, gain and width for each band. Your tuning is saved per mode.
- **A 4th mode.** *Custom* is Music's full-bass base with its own separately saved curve.

You also get battery level and voltage, signal strength, presets, DSP Bass Boost, 3D sound,
voice-prompt control, a tray icon and start-with-Windows.

| Movie: fixed dialogue lift + your 5 bands | Podcast: fixed bass cut, shown as it really is |
|---|---|
| ![Movie mode equalizer](assets/screenshots/movie.png) | ![Podcast mode equalizer](assets/screenshots/podcast.png) |

## Requirements

- Windows 10 or 11 with Bluetooth
- Python 3.10 or newer ([python.org](https://www.python.org/downloads/); tick *Add python.exe to PATH*)
- A Crusher Evo **paired with Windows** in the normal Bluetooth settings

Tested with Crusher Evo firmware 2.2.0. Other 2.x firmware should work but is untested. The
newer *Crusher Evo RC* uses different hardware and is **not** supported.

## Run

Double-click **`run.bat`**. The first run creates a private Python environment and installs the
dependencies, then the app opens. After that, `run.bat` (or `EvoCompanion.pyw`) starts it straight away.

The app finds the paired headset by itself. Closing the window keeps it running in the tray,
which is where the keep-alive lives. Turn on **Start with Windows** to have it ready at sign-in.

## Good to know

- **Connecting takes 10–20 seconds.** The headset is slow to open its control channel while
  audio is connected. Keeping the app in the tray means you only wait once.
- **The headset doesn't store your EQ.** It reloads its factory tuning on every mode change
  and power cycle, so the app re-applies your saved bands whenever you pick a mode
  (about 1–2 seconds). With the app closed, the headset uses its stock modes.
- **Each mode keeps its own character.** Bands 6–8 of every mode are fixed in the firmware and
  sit on top of your 5 bands. Movie adds a dialogue lift at 4 kHz. Podcast cuts the bass below
  about 130 Hz, so bass boosts (and the Sensory Bass slider) do little in Podcast. For bass,
  use Music or Custom.
- **The keep-alive costs some battery**, because the headset stays in streaming mode. If the
  start of sounds is still clipped, switch the signal to *Ultra-low noise* (−90 dBFS,
  far below audibility).
- **DSP Bass Boost** is the chip's own enhancer, separate from the physical slider. It can
  distort at higher volume.

## FAQ

**Is there a Skullcandy app for Windows or PC?**
The official Skullcandy app only exists for Android and iOS. Evo Companion brings the Crusher Evo
controls to Windows, plus features the phone app doesn't have.

**Why is the start of every sound cut off on my Bluetooth headphones in Windows?**
Windows suspends the Bluetooth (A2DP) audio stream when nothing plays. Restarting it takes a
moment, and the first part of the next sound is lost: notification sounds, the first word of a
video, the first beat of a song. Evo Companion keeps the stream open with silent audio so it
never sleeps.

**Can I get more than the three EQ presets on the Crusher Evo?**
Yes. The headset's chip has a parametric EQ that the phone app doesn't expose. Evo Companion
gives each mode an editable 5-band EQ and adds a fourth Custom mode.

**Does it work with the Crusher Evo RC, Crusher ANC or other models?**
Not yet. It's built and tested for the Crusher Evo (model S6EVW, firmware 2.x).

**Does the Sensory Bass slider still work?**
Yes, it's independent of the app. It needs deep bass to react to, so it works fully in Music,
Movie and Custom but does little in Podcast, which cuts the bass by design.

## How it works

The headset exposes Qualcomm's GAIA control protocol over Bluetooth LE. Evo Companion uses it to
switch modes and to read and write the EQ parameters of the headset's DSP. The interface is a
local HTML/SVG page shown in a native window (WebView2). Nothing leaves your computer: there are
no accounts, no telemetry and no network calls. Settings live in `%APPDATA%\EvoCompanion`.

## Disclaimer

This is an independent project. It is not affiliated with, endorsed by or supported by the
headset's manufacturer. All trademarks belong to their owners. Use at your own risk.

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free for personal, non-commercial use.
Commercial use of any kind is not permitted.
