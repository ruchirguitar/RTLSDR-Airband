# Frequency Recorder GUI

A local web app for running RTLSDR-Airband as a frequency recorder: add any AM/NFM frequency as a card instead of editing libconfig, listen to it live in your browser, browse and manage recorded clips, and control the engine process — all from `http://127.0.0.1:5050`. Works with any frequency your receiver's bandwidth covers (amateur radio, aviation, marine, simplex, ...) — see "Responsible & legal use" below.

The engine itself (`src/`) is unmodified. This is a layer on top: it reads and writes the same `.conf` files RTLSDR-Airband has always used, and starts/stops the same `rtl_airband` binary.

## Requirements

- Python 3.10+ on Linux, macOS or Windows
- `rtl_airband` built **with `-DNFM=ON`** — required for FM demodulation, which is the whole point of this tool. Without it, any channel set to NFM will make the engine refuse to start ("unknown modulation").
  ```bash
  sudo apt-get install build-essential cmake pkg-config libmp3lame-dev libshout3-dev 'libconfig++-dev' libfftw3-dev
  mkdir build && cd build && cmake -DNFM=ON ../ && make && sudo make install
  ```
- ffmpeg, for merging net sessions — installed automatically by `pip install -r requirements.txt` (the `imageio-ffmpeg` package ships a binary). A system ffmpeg is used instead if one is on the PATH; on 32-bit ARM, where no bundled binary exists, `sudo apt install ffmpeg`.
- Transcription (optional to use, installed by the same `pip install`): `faster-whisper`. The speech model itself downloads the first time you transcribe — see "Transcription" below.

## Run it

```bash
cd gui
pip install -r requirements.txt
python3 app.py
```

Open `http://localhost:5050`.

The GUI is served by waitress, a production web server that runs the same on Linux, macOS and Windows. Without waitress installed, it falls back to Flask's built-in server.

**Windows (in progress):** the engine builds natively with MSYS2 (see `windows_build.yml` in `.github/workflows/`). Put `rtl_airband.exe` and its DLLs in `gui/engine/`; the GUI uses that copy when the binary setting is the default `rtl_airband` and it isn't on PATH. The RTL-SDR needs the WinUSB driver, installed once with [Zadig](https://zadig.akeo.ie/). On Windows the GUI stops the engine by closing its input, rather than with a signal, so the recording being written is finished properly.

A fresh install opens `configs/ham_2m_fm.conf`, generated on first run: one RTL-SDR at 145.000 MHz listening to 145.500 MHz NFM, recording per frequency, with filenames in this computer's local time (`localtime = true`). New configs made with **+ New** start from the same template. Upstream's airband examples are still in the config dropdown.

### Access from other devices

By default the GUI only listens on this computer, and nothing on it needs a password. To open it from a phone or laptop on your network:

1. On the computer running it, set a password in **Process Control → Access from other devices**.
2. Start it with `python3 app.py --lan`.
3. On the other device, open `http://<that computer's address>:5050` and log in.

Without a password, other devices are refused even with `--lan`. Changing the password logs every device out. The connection is plain HTTP, so use this only on a network you trust.

Regardless of `--lan`, the GUI refuses state-changing requests sent from other websites (a foreign `Origin`), and requests addressed to a non-localhost name from this computer. Together these block cross-site request forgery and DNS-rebinding attacks from a web page open in your browser.

## Tabs

**Frequencies** — the main view. One "Receiver" panel (device index, gain, center frequency, correction — assumes a single SDR) with an inline reminder that every frequency below must fall within the receiver's tuned bandwidth around Center frequency (roughly ±1.2 MHz by default), and a card per frequency ("Frequency 1", "Frequency 2", ...):
- Frequency and a modulation dropdown (NFM / AM). A channel with no modulation set at all shows as AM (the engine's real default) rather than silently picking one for you — the field is only written once you actually change it.
- A squelch level, 0–9, like the SQL knob on a handheld radio. 0 is "always open" (the engine's own meaning for that setting), 5 is close to the engine's built-in auto default, 9 needs a strong signal. This maps to `squelch_snr_threshold` (2 dB per level) under the hood; a channel using the older absolute `squelch_threshold` (dBFS) instead shows a note pointing at the Advanced tab rather than fighting with it.
- **Record to file** and/or **Stream to Icecast** — independent toggles, not either/or; click either button to turn that output on or off, each shows its own fields below it, and both can be on at once. New file outputs default to a per-frequency folder plus a frequency-first filename (see "Recordings archive" below) — a "↻ Use frequency-based directory + filename" button recomputes both on demand for a card created before this existed.
- **Enable live listening** — adds a `udp_stream` output on a fixed local port and shows a Listen/volume/mute control once you Save and Restart. See "Live listening" below.

**Recordings** — lists clips from a configurable recordings folder, grouped by date, with inline playback, download, **Open folder** (opens it in the file manager of whichever machine runs this GUI — not useful over an SSH tunnel), and **Delete** (permanent, confirmed before it happens).

**Process Control** — the binary path, the live-audio sample rate setting, and a live tailing log. Start/Stop/Restart themselves live in the bar under the header, not this tab (see below).

**Advanced** — the full config tree (every field RTLSDR-Airband supports: multiple devices, mixers, scan mode, ...), for anything the Frequencies tab doesn't model. Editing here or in Frequencies updates the same in-memory config either way.

**Raw Config** — the config file as text, with syntax validation before saving.

**Help / FAQ** — an in-app reference for every setting above (what gain/correction/squelch actually do, the bandwidth constraint in detail, the live-listening sample rate, recordings management, and why there's no waterfall), so you don't need to leave the app to look anything up.

**Start / Restart / Stop**, and the running/stopped status, sit in a bar directly under the header — visible on every tab, not just Process Control, since it's the action you'll reach for constantly. Start and Restart save the current config first (RTLSDR-Airband reads its config once at startup, so restarting against a stale on-disk file would defeat the point); Stop just stops. The header's own **Save** button is there for saving without also (re)starting anything.

## Live listening

Each channel with live listening enabled gets its own fixed UDP port (127.0.0.1, base port 17300 + channel index) carrying the engine's raw demodulated audio (see `src/udp_stream.cpp`). The GUI's Python server listens on that port, buffers incoming audio, and the browser polls for new bytes and schedules them through the Web Audio API.

One setting to get right: **the sample rate**. RTLSDR-Airband demodulates at 16 kHz if built with `-DNFM=ON`, or 8 kHz otherwise. The GUI can't detect this from the running binary, so it's a setting on the Process Control tab (default 16000) — if audio sounds sped up or slowed down, that's the first thing to check.

Live listening requires Save + Restart after checking the box, since it adds a new output to the config and the engine only reads config at startup.

## Recordings archive

Points at a single folder (Recordings tab → Recordings folder). Any `.mp3`/`.wav`/`.ogg` file found anywhere under it (recursively) is listed, newest first, with **Open folder** (file manager of whichever machine runs this GUI) and **Delete** (permanent, confirmed). Serving is restricted to that folder — no path traversal outside it.

New file outputs lay clips out frequency-first, then by date:

```
airband-recordings/
  145.400/
    2026/09/30/
      145.400_MyStation_20260930_143012.mp3
  120.225/
    2026/09/30/
      120.225_Ground_20260930_091500.mp3
```

The `2026/09/30` nesting is the engine's own `dated_subdirectories` behavior (`make_dated_subdirs` in `src/helper_functions.cpp`); the `145.400`/`120.225` folder above it is this GUI's own default `directory` value, one per frequency. Grouping by frequency first is meant to make it easy to script something like "process today's clips for frequency X as one batch" (e.g. a transcription/summarization pass) without cross-referencing filenames. A channel whose file output predates this layout keeps its old directory/filename until you click "↻ Use frequency-based directory + filename" on its card.

## Net sessions

A net produces a new file every time squelch closes. The engine already leaves the silence out of each file (`process_outputs` in `src/output.cpp` stops writing while squelch is closed), but joining them back to back would hide every change of speaker. **Recordings → Net sessions** finds stretches of transmissions on a date — transmissions separated by less than the "new session after silence of" gap, 60 s by default — and merges each into one file with a short, quiet 880 Hz beep at every join. Originals are never touched.

```
145.400/2026/12/21/
  145.400_Net_20261221_071500.mp3          <- originals, unchanged
  145.400_Net_20261221_071506.mp3
  ...
  sessions/
    145.400_Net_20261221_071500_session_5.mp3   <- merged: 5 transmissions, 4 beeps
    145.400_Net_20261221_071500_session_5.json  <- timing sidecar
```

The JSON sidecar lists every transmission's offset in the merged file (sample-accurate: clips are decoded to measure them, since the engine's VBR MP3s carry no duration header), its length, its source clip and its original timestamp — for lining up a transcript with who spoke when. Merged audio is 16 kHz mono, Whisper's native rate. Session dates and timestamps follow the engine's clock: UTC unless the config sets `localtime = true`.

Two per-output settings on "Record to file" affect what gets merged:
- **End a clip after silence of** (`split_max_idle_time`, engine default 0.5 s). Squelch flutter on a weak signal can split one transmission in two, which puts a beep mid-sentence; 1–2 s avoids that at the cost of occasionally joining a very quick reply onto the previous transmission.
- **Discard blips shorter than** (`split_tx_drop_shorter_than`, new outputs default to 0.3 s). Drops files from a key-up with nothing said. Needs an engine built from current source; older builds ignore the key.

## Transcription

A merged net session can be transcribed with **Transcribe** on its row in Recordings → Net sessions. Each transmission, as listed in the session's timing sidecar, is transcribed on its own, so the transcript follows the radio turns and never runs across a beep:

```
[07:15:00] (en) This is VU2ABC, net control for the morning net. Stations please call in now, over.
[07:15:08] (en) ...
[07:15:16] (hi) ...
```

Outputs sit next to the session: `<session>.transcript.<denoise>.txt` / `.json` (or `.translation.` when translating). The JSON keeps each transmission's original timestamp, offset in the session, detected language and text, plus the speech length and how long the job took on this machine.

It runs locally with [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (int8 on the CPU, one job at a time — Whisper uses every core). After the one-time model download nothing leaves the machine.

Settings, in the Net sessions panel:
- **Speech model** — `small`, `medium`, `large-v3-turbo` (default) or `large-v3`. The first job downloads it (about 0.5 GB up to 3 GB) and shows progress; on a slow connection that can take hours. Downloads are anonymous, which Hugging Face rate-limits.
- **Languages** — codes Whisper may choose between, per transmission (default `en, gu, hi`). Left unrestricted it often labels Gujarati as Marathi or Bengali. Expect English best, Hindi decent, Gujarati weakest.
- **Output** — original language, or translate to English. `large-v3-turbo` was trained without translation data; use `medium` or `large-v3` to translate.
- **Denoise** — `off` / `light` / `strong` (ffmpeg's `afftdn` spectral denoiser), applied only to the copy given to Whisper, never to recordings. It often helps less than expected and strong settings can smear consonants, so **Compare denoise** transcribes a session both ways and shows them side by side.

Whisper can invent a sentence on static or empty audio; the engine's blip filter and Whisper's voice-activity filter reduce this. Treat transcripts as a guide, not a record.

### CTCSS tone notch

Each frequency card has **Remove CTCSS tone · Hz**. CTCSS tones (67–254 Hz) sit above the engine's default 100 Hz highpass, so a tone-coded frequency records a hum under every transmission. Setting the tone writes the channel's `notch` (always as a float — the engine rejects a whole-number `notch`); blank removes it.

## On a phone

On screens narrower than 640 px:
- The Start / Restart / Stop bar stays pinned at the top while you scroll.
- Tabs sit in one row you can swipe sideways.
- Cards, settings and the Advanced editor stack in one column.
- Inputs use 16 px text so phones don't zoom in when you tap one.

Open it from the phone with `--lan` and a password; see *Access from other devices*.

## Activity

The **Activity** tab shows how busy each frequency is.

- **Live levels.** For each frequency, a meter shows the signal (bar), the noise floor (shaded) and the squelch threshold (amber line). It's marked ON AIR while squelch is open. **Turn on live levels** adds `stats_filepath` and `stats_update_interval = 1.0` to the active config, so the engine writes its levels to a small file in the system temp folder every second. Press Restart afterwards.
  - Engines built before `stats_update_interval` existed ignore that key and update every 15 s instead.
  - The engine reports dBFS only for signal and noise. The squelch line is placed using the same fixed offset between raw level and dBFS.
- **History.** Per frequency folder: when it was last heard, transmissions today and this week, a by-hour-of-day chart over 7 days, and a per-day chart over 14 days. These are counted from the recording filenames, one clip per transmission, so no audio is decoded and months of recordings stay fast. Times are as written in the filenames: local with `localtime = true`, otherwise UTC.

## Running unattended

For a PC that records around the clock. The settings are in **Process Control → Running unattended**.

- **Restart the engine by itself** (on by default). If the engine stops without being asked to, the GUI restarts it after 5, 10 and 30 seconds, then every 60 seconds. The wait resets after a run of 5 minutes. This covers an unplugged dongle: the engine exits once its only receiver fails, every restart fails at once while the dongle is missing, and the first restart after it is plugged back in succeeds. The status bar shows "restarting in N s", and a banner explains known failures in plain words. A config error is not retried, since retrying can't fix it.
- **Start the engine when the GUI starts.** Recording resumes after a reboot or power cut. Pair this with the boot service below.
- **Delete individual clips older than N days** (0, the default, keeps everything). Runs once an hour. It deletes only the engine's single-transmission clips, judged by the date in their filename. Merged sessions, transcripts, unfinished `.tmp` files and anything without an engine timestamp are never touched. Before you save, the GUI tells you how many clips and how much space the new setting would delete.
- **Disk space.** The tab shows how much the recordings use and how much is free. A banner warns on every tab when less than 2 GB or 10% is left: the engine stops writing when the disk is full.

### Start at boot (Linux)

```bash
gui/install/install_linux_service.sh          # add --lan for phone access
gui/install/install_linux_service.sh --uninstall
```

This installs a systemd service that runs the GUI as your user from boot, before anyone logs in. Use `PYTHON=/path/to/venv/bin/python3` if the requirements are in a virtualenv. Your user must be able to open the dongle without root, which the usual RTL-SDR udev rules allow. When the service stops, the GUI stops the engine first, so the recording in progress is closed cleanly.

## Search

**Recordings → Search transcripts** finds a word or callsign in every transcribed net, optionally between two dates. Spacing is ignored, so `VU2 2PR` finds `VU22PR` and `VU 22 PR`. Gujarati and Hindi match as typed. Each hit shows the transmission's time, frequency and language:
- **Play** plays just that transmission out of the merged session.
- **Show net** opens that day's sessions.

When a session was transcribed with several denoise settings, each transmission is listed once, from the least-denoised transcript. Only transcribed nets are searched, newest first, up to 200 hits.

## Theme

The 🌙/☀️ button in the header switches between dark and light; the choice is remembered per-browser (`localStorage`), not shared between devices or with the server.

## Responsible & legal use

This tool can record or stream whatever your receiver picks up on the frequencies you configure. Radio laws vary by country and by the type of transmission — publicly broadcast, unencrypted traffic (like amateur/ham radio) is treated very differently in most places than private, licensed commercial, encrypted, or cellular traffic. This project provides the tool only; it's on you to know and follow the rules that apply where you are and to what you're monitoring. When in doubt, check with your local telecommunications regulator. (Also in the app itself: Help / FAQ tab.)

## Known limitations

- The Frequencies tab assumes a single SDR device (`devices[0]`). Multiple devices, mixers, and scan mode work fine but only through the Advanced or Raw Config tabs.
- No waterfall/spectrum display. The engine has no output that exposes spectrum data today (only demodulated audio), and a single RTL-SDR dongle can't be shared with a second process to get it elsewhere — this would need a new feature added to the C++ engine itself, not just the GUI.
- This is a development server (Flask's built-in one), meant for local/LAN use on the same machine as the SDR — not hardened for exposing over the open internet.
- Saving from the Frequencies tab rewrites the config file, and the config library can't keep comments in place. The comment block at the top is carried over. The first time other comments would be lost, the original is kept next to it as `<name>.conf.orig`. Use Raw Config to edit a commented file without losing anything.
- Transcription jobs are kept in memory: restarting the GUI forgets queued jobs and finished-job history. Finished transcripts are files and are never lost.

## Tests

```bash
cd gui
python3 -m unittest discover -s . -p "test_*.py" -v
```

CI runs them on Linux, macOS and Windows (`.github/workflows/gui_tests.yml`).
