# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

Planned as 0.2.0.

### Added

- Waveform viewer: shows a recording as thin vertical lines on a dark background. The height is the loudness
  and the colour is how bright the sound is (spectral centroid), from purple for deep sounds through pink, red and
  orange to yellow for the brightest; silence is a flat line. A time ruler, the file name, length and format, and
  a small colour scale.
- Listening in the viewer: Play / Pause (Space), click the wave to play from there, Left / Right to jump 5 s.
  The play line follows what is heard (measured within 0.03 s). The mouse wheel zooms where the pointer is,
  Shift+wheel or the scroll bar moves, double-click or Show all shows everything; the time under the pointer is
  shown. The window can be resized.
- The viewer opens from the Saved window (Waveform), from a small button next to each recent recording (a click
  on the row still plays it), and from the command line: `lyresbird FILE`. WAV, MP3 and FLAC; WAV also opens
  without ffmpeg.
- Long files open at once: the audio is read piece by piece in the background and the wave fills in as it is
  ready (a one-hour WAV in about 9 s). Results are cached in `~/.cache/lyresbird` (at most 64 MB) and read again
  when the file changes.
- Playback runs in its own process (feeding `pw-cat`); it is not listed as a source, it stops before a recording
  starts and stays off until the recording ends, so it never ends up in "All system audio".

### Changed

- numpy is now a dependency (installed into the app's virtual environment).
- `uninstall.sh` also removes the waveform cache. `install.sh` names `pw-cat` if it is missing.

## [0.1.0] - 2026-12-25

First public version.

### Added

- Source panel: lists the apps that are playing audio right now, with a live level meter, the app icon and the
  title of what is playing. Audible sources are sorted to the top; rows stay in place while the mouse is over
  the list. The three most recent recordings can be played from the panel.
- Recording of one app's audio stream or of all system audio, as 48 kHz 16-bit stereo WAV, through PipeWire
  (`pw-record`). The recording never picks up other apps.
- Source following: when the recorded stream pauses, the recording keeps running and records silence. When it
  closes and the same app opens a new stream (the next video, a reloaded page), the new stream is attached
  automatically if the match is clear. Otherwise the app asks, and the new audio is kept in a separate file until
  you answer.
- Top bar icon with the elapsed time (GNOME with the AppIndicator extension). Falls back to a plain tray icon or a
  small recording window.
- "Saved" window: rename in place, delete to Trash with undo, open the folder, play. MP3 (192 kbps) or FLAC
  conversion with a sample-exact check for FLAC; the choice is remembered for the next recordings.
- Optional GNOME keyboard shortcut (Super+Shift+R by default). It is never added over a key that is already in
  use.
- User-level `install.sh` and `uninstall.sh`. Uninstalling never touches recordings.
- All user-facing text in one catalog (`lyresbird/i18n.py`), ready for translations.
- Fast unit tests, plus PipeWire tests that play on a virtual output.
