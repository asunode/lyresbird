# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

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
