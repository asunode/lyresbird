# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-12-26

### Added

- Waveform window: shows a recording as thin vertical lines on a dark background. The height is the loudness
  and the colour is how bright the sound is (spectral centroid), from purple for deep sounds through pink, red and
  orange to yellow for the brightest; silence is a flat line. A time ruler, the file name, length, format and the
  file's real peak level (dBFS), and a small colour scale.
- The picture is scaled to the loudest moment of the recording, so a quiet recording fills the area as well as a
  loud one (about 85 % of the height); only the picture changes, never the sound. A recording that is only faint
  noise stays small.
- Listening in the viewer: Play / Pause (Space), click the wave to play from there, Left / Right to jump 5 s.
  The play line follows what is heard (measured within 0.03 s). The mouse wheel zooms where the pointer is,
  Shift+wheel or the scroll bar moves, double-click or Show all shows everything; the time under the pointer is
  shown. The window can be resized.
- Recordings play in the waveform window: Play in the Saved window and a click on a recent recording open it there
  and start playing (the same file goes on from where it was). It also opens from the command line:
  `lyresbird FILE`. WAV, MP3 and FLAC; WAV also opens without ffmpeg.
- In the waveform window: Open folder, Open in another player (the system's default player), and New recording
  (back to the source panel).
- When the Saved window and the waveform window show the same recording, renaming it, converting it, deleting it
  and Undo show up in the waveform window at once; it keeps its place and goes on playing after a rename or a
  conversion.
- Long files open at once: the audio is read piece by piece in the background and the wave fills in as it is
  ready (a one-hour WAV in about 9 s). Results are cached in `~/.cache/lyresbird` (at most 64 MB) and read again
  when the file changes.
- Playback runs in its own process (feeding `pw-cat`); it is not listed as a source, it stops before a recording
  starts and stays off until the recording ends, so it never ends up in "All system audio".
- README: a tip on which volumes change the recording level (the app's own volume and its per-app volume do,
  the main volume does not), measured on the virtual output.

### Changed

- Play in the Saved window and the recent recordings no longer open an external player (see above); there is no
  separate Waveform button any more.
- numpy is now a dependency (installed into the app's virtual environment).
- Tests: when the recorder gives no result or does not stop, the error shows its exit code, its last output lines
  (such as its own error) and, if it hangs, the stack of each thread.
- `uninstall.sh` also removes the waveform cache. `install.sh` names `pw-cat` if it is missing.

### Fixed

These faults were already in 0.1.0.

- Recording "All system audio" sometimes failed right at the start with "Audio output not found", most often while
  other apps were starting or stopping sounds (in the tests, about once in 45 starts). Lyresbird read PipeWire's
  list of audio devices and streams before it was complete, so the list looked empty. It now waits for the whole
  list. For
  the same reason the source panel could open with an empty list for a moment. Recording a single app was not
  affected.
- The command-line recorder (`lyresbird-record`) could, rarely, hang instead of stopping after Ctrl+C or when it
  was told to quit (for example at logout), most often when two such signals came close together. The file was
  fine up to the last second, but the program did not end. Recordings started from the app were not affected.
- The desktop test of the keyboard shortcut used the same setting as the app's real shortcut, so running it
  removed your own Lyresbird shortcut. It now uses a setting of its own and checks that yours is unchanged.
- Two PipeWire tests failed now and then although the recording was correct: they measured a tone over the whole
  file at once, and the result depended on chance. They now measure the tone in short pieces.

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
