<p align="center">
  <img src="lyresbird/data/lyresbird.svg" alt="Lyresbird app icon: a lyrebird whose lyre-shaped tail looks like a sound wave" width="96" height="96">
</p>

# Lyresbird

Lyresbird lets you record audio from any app on Linux. It records just one app (a browser, a music player, a
call) or all system audio. It uses PipeWire and shows a small window where you pick what to record. Afterwards it
shows the recording as a coloured waveform and plays it from any point you click.

Lyresbird is not related to any other project called Lyrebird. Only record content you have the right to
record.

<p align="center">
  <img src="docs/screenshots/panel_light.png" alt="The source panel in the light theme: apps playing audio, each with a level meter, and recent recordings" width="420">
  <img src="docs/screenshots/panel_dark.png" alt="The same source panel in the dark theme" width="420">
</p>
<p align="center">
  <img src="docs/screenshots/viewer_dark.png" alt="The waveform window: thin vertical lines on a dark background, coloured from purple for deep sounds to yellow for bright ones, the length, format and peak level above, a time ruler below, and Play, a colour scale, Show all, Open folder, Open in another player and New recording" width="640">
</p>

## Screenshots

<p align="center">
  <img src="docs/screenshots/recording_dark.png" alt="The recording window: elapsed time, the recorded app and a Stop button" width="340"><br>
  <em>Recording</em>
</p>
<p align="center">
  <img src="docs/screenshots/finish_light.png" alt="The Saved window: file name, length and size, the WAV, MP3 and FLAC choice, and Delete, Open folder and Play" width="400"><br>
  <em>Saved</em>
</p>

The app and song names in the screenshots are made up.

## Features

- **One app or the whole system.** The panel lists the apps that are playing audio right now, each with a live
  level meter. Click one and recording starts. Other apps never end up in the recording.
- **Follows the source.** If the video pauses, the recording keeps going and records silence. If the app closes
  the stream and opens a new one, Lyresbird attaches the new stream when the match is clear. This happens with
  the next video in a playlist or a reloaded page. When the match is not clear, it asks first, and keeps the new
  audio in a separate file until you answer.
- **Out of the way while recording.** The elapsed time is shown in the top bar, and its menu has Stop. Without a
  top bar icon, a small recording window is shown instead.
- **Saved window.** Rename the file in place, play it in the waveform window, open its folder, or delete it to
  the Trash with Undo.
- **WAV, MP3 or FLAC.** Recordings are captured as WAV (48 kHz, 16-bit, stereo) and can be converted in the Saved
  window:
  - **MP3** (192 kbps): the original WAV is moved to the Trash, so you can get it back.
  - **FLAC**: Lyresbird decodes the FLAC file and checks that its samples are identical to the WAV, sample for
    sample. Only then is the WAV deleted. If they differ, the WAV stays and an error is shown.
  - The format you choose is remembered and applied automatically to your next recordings.
- **Recent recordings.** The newest three recordings are listed in the panel; a click plays one in the waveform
  window.
- **Waveform window.** Recordings play here: see the recording and listen from any point. The height of each
  line is the loudness, and its colour is how bright the sound is: deep sounds are purple, then pink, red and
  orange, the brightest yellow. Silence is a flat line. The picture is scaled to the loudest moment, so quiet
  recordings are easy to see too; the real peak level is written above it. Click to play from there, zoom with the
  mouse wheel where the pointer is, and see the time under the pointer. Long files open at once and fill in while
  they are read; the result is cached.
- **Optional keyboard shortcut** (GNOME): press it to open the panel, and press it while recording to stop. It is
  never put on a key that is already used.
- Light and dark theme, following the system.

Recordings are saved in your Music folder, in a `Lyresbird` subfolder (for example `~/Music/Lyresbird`). Files are
named after what was playing and when, for example `Morning-Tide_2026-12-25_10-15.wav`.

## Requirements

- Linux with **PipeWire** and its command-line tools `pw-record`, `pw-dump` and `pw-cat` (Debian/Ubuntu package:
  `pipewire-bin`). `pw-cat` is only needed to listen in the waveform window.
- **Python 3.10 or newer** with the `venv` module (Debian/Ubuntu: `python3-venv`).
- **PySide6** (Qt for Python) and **numpy**. The install script installs them from PyPI into a private virtual
  environment, so you need an internet connection the first time.
- Optional:
  - `ffmpeg` and `ffprobe`, for MP3 and FLAC (converting, and showing them in the waveform window); WAV works
    without them.
  - `gdbus` (`libglib2.0-bin`), to show song titles from media players.
  - `python3-gi` for the system Python, for the elapsed time in the top bar. GNOME also needs the AppIndicator
    extension, which Ubuntu includes.
  - `setpriv` (`util-linux`), so that the `pw-dump` helper also stops if the app crashes.
  - `gsettings`, for the keyboard shortcut.

The install script checks these and names anything that is missing. It never installs system packages.

**Tested on:** Ubuntu 26.04 with GNOME 50.1 (Wayland), PipeWire 1.6.2, Python 3.14.4, PySide6 6.12.1 and ffmpeg
8.0.1. Other distributions and desktops with PipeWire should work, but they have not been tested. On desktops
without a tray, Lyresbird shows a recording window instead.

## Install

```bash
git clone https://github.com/asunode/lyresbird.git
cd lyresbird
./install.sh
```

The script installs everything for your user only, under `~/.local/share/lyresbird` (the app),
`~/.local/share/applications` (the menu entry) and `~/.local/share/icons` (the icon). Then open **Lyresbird** from
the app menu.

To also add the keyboard shortcut Super+Shift+R (GNOME):

```bash
./install.sh --shortcut
```

Or choose another key, for example `./install.sh --shortcut '<Super><Alt>r'`. If the key is already used by
another shortcut, nothing is changed. The script tells you which shortcut uses it and suggests free keys.

To update, run `git pull` and `./install.sh` again.

## Usage

1. Start something that plays audio, then open Lyresbird. The panel lists the apps that are playing now.
2. Click the app you want to record, or **All system audio**. Recording starts right away and the panel closes.
3. To stop, use **Stop** in the top bar menu, the recording window or the keyboard shortcut.
4. The **Saved** window shows the file. Type a new name and press Enter to rename it. Choose MP3 or FLAC to
   convert it (see Features for what happens to the WAV), or delete it to the Trash (Undo is offered for
   10 seconds). The window closes by itself after a minute unless you are using it.

**Play** in the Saved window, or a click on a recent recording, opens the recording in the waveform window and
plays it. You can also open any WAV, MP3 or FLAC file with `~/.local/share/lyresbird/venv/bin/lyresbird FILE`.

- **Play** / **Pause**, or the Space bar. A line shows where playback is.
- Click the waveform to play from that point. The Left and Right arrow keys jump 5 seconds.
- The mouse wheel zooms in and out where the pointer is. Shift+wheel, a sideways wheel or the scroll bar moves
  along the recording. Double-click the waveform, or click **Show all**, to see all of it again.
- **Open folder** shows the file in the file manager, **Open in another player** opens it in your default audio
  player, and **New recording** brings back the source panel.
- Renaming, converting, deleting and Undo in the Saved window show up here at once.
- The window can be resized from its edges. Playback stops when a recording starts.

**Tip: avoid quiet recordings.** Lyresbird records the sound an app sends out, before the main volume. So:

- Keep the app's own volume up (for example the volume slider of the video player in a web page) and its volume
  in the system sound settings (the per-app volume). Both make the recording quieter: on a test page, half volume
  in the page took 6 dB off the recording, and half volume for the app in the system mixer took 18 dB off.
- The main (system) volume does not change the recording. Turn it down if it is too loud while you record.

Lyresbird never raises or lowers the level of a recording by itself.

If the recorded app opens new audio and it is not clear that it belongs to the recording, a small window asks
**Add to recording** or **Don't add**. The recording continues while it waits. If you never answer, the new audio
is saved next to the recording as a separate file.

There is also a command-line recorder:

```bash
~/.local/share/lyresbird/venv/bin/lyresbird-record --list
~/.local/share/lyresbird/venv/bin/lyresbird-record --source SERIAL --duration 60
```

Run it with `--help` for all options.

## Uninstall

```bash
./uninstall.sh
```

Close Lyresbird first; the script refuses to run while it is open. It removes the app, the menu entry, the icon,
the settings (`~/.config/lyresbird`), the waveform cache (`~/.cache/lyresbird`) and the keyboard shortcut, if it
was added. **Your recordings are not touched.** Delete `~/Music/Lyresbird` yourself if you no longer want them.

## Known limitations

- Only PipeWire is supported. There is no plain PulseAudio or JACK backend.
- The elapsed time in the top bar needs a StatusNotifierItem host. On GNOME this is the AppIndicator extension.
  Without one, a small recording window is shown instead.
- The keyboard shortcut is set up for GNOME only. On other desktops, bind the command
  `~/.local/share/lyresbird/venv/bin/lyresbird --shortcut` to a key yourself.
- Song titles come from the app's audio stream or from MPRIS. Some apps (Chrome, for example) only say
  "Playback". The file is then named after the app.
- Recording is always 48 kHz 16-bit stereo. MP3 is fixed at 192 kbps.
- A recording stops by itself after 3 hours.
- The waveform colour is the spectral centroid, a measure of how bright the sound is, not the musical note. When
  deep and high sounds play together, the colour shows their balance.
- In the waveform window, after a click or a jump in an MP3 or FLAC file the sound starts about 0.15 s later
  (ffmpeg starts decoding at the new point); in a WAV file about 0.05 s later. Playback goes to the default output.
- The interface is in English only for now. All texts are in `lyresbird/i18n.py`, ready for translations.

## Development and testing

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

A plain `pytest` run takes a few seconds and needs no audio hardware. It covers file names, the WAV writer,
conversion (if ffmpeg is installed), settings, paths, the waveform analysis (colours of known tones, heights,
silence, damaged files, the cache) and the windows, which are drawn offscreen.

The PipeWire tests need a running PipeWire session. They also need the system Python with `python3-gi` and
GStreamer (`gstreamer1.0-plugins-good` for `pulsesink`); this plays the test tones. The tones go to a temporary
virtual output, so you hear nothing, and the default output is checked before and after. The app runs offscreen,
so no windows open. A memory guard stops the run if PipeWire or the test processes use too much memory. Running it
in a memory-limited scope is a good idea as well:

```bash
systemd-run --user --scope -p MemoryMax=1G -p MemorySwapMax=0 .venv/bin/python -m pytest -m "pipewire and not slow and not desktop"
systemd-run --user --scope -p MemoryMax=1G -p MemorySwapMax=0 .venv/bin/python -m pytest -m "pipewire and slow"
.venv/bin/python -m pytest -m "pipewire and desktop"
```

- `-m "pipewire and not slow and not desktop"` runs the tests below, in about five minutes. (A plain
  `-m pipewire` would also run the two below it.) They cover:
  - following a source that pauses, closes, reopens or changes title;
  - the question window;
  - the panel and the Saved window: rename, Trash and undo;
  - the three formats;
  - crashes of the app, the converter and ffmpeg;
  - the shortcut command;
  - the waveform window: Play in the Saved window and a click on a recent recording play the file there; what is
    heard after a click or a jump is where it was clicked (within 0.1 s), playback stops before a recording
    starts and never ends up in it, no player process is left behind, and damaged, empty or vanishing files.
- `-m "pipewire and slow"` runs a five-minute recording, and opens one-hour WAV and MP3 files in the waveform
  window (it measures reading time, memory and drawing times; it writes about 800 MB of temporary files).
- `-m "pipewire and desktop"` tests the GNOME shortcut with real key presses. It uses a free, temporary key
  combination under a shortcut entry of its own and removes it at the end; your own Lyresbird shortcut is left as
  it is (the test checks this). It needs write access to `/dev/uinput`.

Test results are also written as JSON to `tests/results/`. `tools/screenshots.py` takes the screenshots used in
this README and saves them in `docs/screenshots`; with `--all` it also saves every other window, in both themes,
for checking.

Code layout:

- `lyresbird/recorder.py`: capture and source following.
- `lyresbird/convert.py`: format conversion.
- `lyresbird/waveform.py`: waveform analysis and its cache; `lyresbird/player.py`: the viewer's player process.
- `lyresbird/ui/`: the PySide6 interface.
- `lyresbird/i18n.py`: all user-facing text.

## License

MIT, see [LICENSE](LICENSE). Lyresbird uses PySide6 (LGPL-3.0) as an unmodified library from PyPI, and runs PipeWire
and ffmpeg as separate programs.
