"""User-facing text, kept in one place so that other languages can be added later.

Every string the user can see in the windows, the tray menu and error messages is looked up here by key:

    from lyresbird.i18n import tr
    tr("finish.title")                       # "Saved"
    tr("finish.info", length="4 s", size="771.0 kB")

To add a language, add a dictionary with the same keys to ``CATALOGS`` (for example ``"de": DE``). Missing keys fall
back to English. The language is taken from ``LYRESBIRD_LANG``, then from ``LANGUAGE`` / ``LC_ALL`` /
``LC_MESSAGES`` / ``LANG``; if none of them names an available catalog, English is used.
"""
from __future__ import annotations

import os

EN: dict[str, str] = {
    # common
    "app.name": "Lyresbird",
    "app.generic_name": "Audio Recorder",
    "app.comment": "Record audio from any app or the whole system",
    "common.close": "Close",
    "common.ok": "OK",
    "common.unknown_title": "(unknown title)",
    "common.unknown_app": "Unknown app",
    "common.new_source": "new source",
    "common.system_audio": "All system audio",
    "common.stream": "Stream {serial}",

    # durations and sizes
    "time.hours": "{n} h",
    "time.minutes": "{n} min",
    "time.seconds": "{n} s",
    "size.bytes": "{n} bytes",
    "size.decimal_point": ".",

    # source panel
    "panel.title": "What do you want to record?",
    "panel.hint": "Recording starts as soon as you click a source.",
    "panel.empty": "No app is playing audio right now.\nSources appear here as soon as something plays.",
    "panel.recent": "Recent recordings",
    "panel.recent_play": "Play: {name}",
    "panel.folder": "Recordings: {path}",

    # recording window and tray
    "rec.title": "Recording",
    "rec.stop": "Stop",
    "rec.finishing": "Finishing…",
    "rec.state_waiting": "Waiting for the source; still recording",
    "rec.state_finishing": "Finishing the recording…",
    "rec.state_starting": "Starting the recording…",
    "rec.limit_reached": "The maximum length was reached; the recording has ended.",
    "rec.guard_stopped": "The source sent data unexpectedly fast; the recording was stopped as a precaution.",
    "tray.recording": "● Recording {time}",
    "tray.tooltip": "Recording audio — {time}\n{source}",
    "tray.tooltip_idle": "Recording audio",
    "tray.show_question": "Show pending question",
    "tray.show_questions": "Show pending questions ({count})",
    "tray.open_window": "Open recording window",
    "tray.open_folder": "Open recordings folder",

    # question window
    "question.title": "New audio started",
    "question.several": "Several new sounds started in the same app.",
    "question.reopened": "The recorded source closed, and new audio started in the same app.",
    "question.ask": "Add this audio to the recording too?",
    "question.meanwhile": "Until you answer, this audio is saved separately. The recording continues.",
    "question.no": "Don't add",
    "question.yes": "Add to recording",

    # finish window
    "finish.title": "Saved",
    "finish.name": "File name",
    "finish.name_tooltip": "Type to rename, then press Enter",
    "finish.info": "Length {length}  ·  {size}",
    "finish.format": "Format {format}",
    "finish.format_tooltip": "Recordings are captured as WAV and converted if you choose MP3 (192 kbps) or FLAC.\n"
                             "Your choice also applies to later recordings.",
    "finish.candidate_saved": "Unanswered new audio ({name}) was saved to a separate file: {file}",
    "finish.not_verified": "The file could not be verified: {error}",
    "finish.trashed": "Moved to Trash.",
    "finish.undo": "Undo",
    "finish.delete": "Delete",
    "finish.open_folder": "Open folder",
    "finish.play": "Play",
    "finish.play_tooltip": "Play it in the waveform window",
    "finish.converting": "Preparing {format} file…",
    "finish.verifying": "Verifying the new file…",
    "finish.close_after_convert": "You can close this when the conversion is done",
    "finish.renamed": "Renamed.",
    "finish.rename_failed": "Couldn't rename: {error}",
    "finish.restore_failed": "Couldn't restore: {error}",
    "finish.no_original": "The original lossless file is no longer in the Trash, so {format} can't be made from the MP3.",
    "finish.file_kept": "{message} The {format} file is still in place.",

    # error window
    "error.title": "Couldn't record",
    "error.details": "Details: {details}",
    "error.no_sources": "Couldn't read audio sources (PipeWire is not reachable).",
    "error.no_folder": "Couldn't create the recordings folder.",
    "error.source_gone": "The selected audio source is gone (it may have closed). Choose it again from the list.",
    "error.no_output": "No audio output was found. Make sure an output is selected in the sound settings.",
    "error.no_pipewire_tools": "The PipeWire tools are not available (pw-record / pw-dump).",
    "error.file_exists": "Couldn't create the recording file: a file with the same name exists.",
    "error.not_writable": "Can't write to the recordings folder.",
    "error.disk_full": "The disk is full.",
    "error.recorder_unexpected": "The recorder reported an unexpected error.",
    "error.recorder_start": "Couldn't start the recorder.",
    "error.recorder_closed": "The recorder closed unexpectedly.",
    "error.partial": "Recording up to that point: {name}",

    # waveform viewer (ui/waveform_window.py)
    "viewer.title": "Waveform",
    "viewer.info": "{length}  ·  {format}",
    "viewer.info_detail": "{length}  ·  {format}  ·  {rate} kHz  ·  {channels}",
    "viewer.mono": "mono",
    "viewer.stereo": "stereo",
    "viewer.channels": "{n} channels",
    "viewer.analyzing": "Reading the audio… {percent}%",
    "viewer.play": "Play",
    "viewer.pause": "Pause",
    "viewer.open_folder": "Open folder",
    "viewer.other_player": "Open in another player",
    "viewer.other_player_tooltip": "Open the file in your default audio player",
    "viewer.new_recording": "New recording",
    "viewer.new_recording_tooltip": "Choose a source and start a new recording",
    "viewer.peak": "peak {db} dBFS",
    "viewer.show_all": "Show all",
    "viewer.show_all_tooltip": "Show the whole recording (or double-click the waveform)",
    "viewer.position": "{position} / {length}",
    "viewer.low": "low",
    "viewer.high": "high",
    "viewer.legend_tooltip": "Height shows loudness, colour shows pitch: deep sounds purple, the highest yellow.",
    "viewer.wave_tooltip": "Click to play from there · Scroll to zoom · Shift+scroll to move · Space: play/pause "
                           "· Left/Right arrow: 5 s",
    "viewer.recording": "Playback is off while a recording is running.",
    "viewer.removed": "The file was moved or deleted.",
    "viewer.error.missing": "The file is no longer there.",
    "viewer.error.empty": "The file is empty; there is no audio to show.",
    "viewer.error.unreadable": "Couldn't read this file. It may be damaged or not an audio file.",
    "viewer.error.unsupported": "This audio format can't be shown.",
    "viewer.error.no_ffmpeg": "Showing {format} files needs ffmpeg. WAV files open without it.",
    "viewer.error.decode_failed": "Couldn't decode this file. It may be damaged.",
    "viewer.error.no_pw_cat": "Playback needs pw-cat (the PipeWire tools).",
    "viewer.error.output_closed": "Playback stopped unexpectedly.",
    "viewer.error.player": "The player closed unexpectedly.",
    "viewer.error.not_open": "The file is not open.",
    "viewer.error.bad_command": "The player got an unknown command.",
    "viewer.error.cancelled": "Reading was cancelled.",

    # file names (names.py)
    "name.empty": "The name can't be empty.",
    "name.slash": "The name can't contain “/”.",
    "name.dot": "The name can't start with a dot (that would hide the file).",
    "name.too_long": "The name is too long.",
    "name.exists": "A recording with this name already exists.",
    "name.restore_exists": "A file with the same name is in the original place, so it couldn't be restored.",
    "name.trash_failed": "Couldn't move to Trash: {error}",

    # conversion (convert.py); keys are the converter's error codes
    "convert.unreadable": "The file couldn't be read.",
    "convert.no_audio": "The file has no audio stream.",
    "convert.decode_failed": "The file couldn't be read to the end.",
    "convert.unknown_format": "Unknown format: {format}",
    "convert.lossy_delete": "The source is not deleted for a lossy format (it is moved to Trash).",
    "convert.source_format": "The audio format of the source file couldn't be read.",
    "convert.failed": "Conversion failed.",
    "convert.wrong_codec": "The new file is not in the expected format.",
    "convert.rate_mismatch": "The new file has a different sample rate or channel count.",
    "convert.samples_mismatch": "The audio samples in the new file are not identical to the original recording.",
    "convert.length_mismatch": "The length of the new file doesn't match the original recording.",
    "convert.cancelled": "Conversion was cancelled.",
    "convert.unexpected": "Conversion failed with an unexpected error.",
    "convert.start_failed": "Couldn't start the converter.",
    "convert.closed": "The converter closed unexpectedly.",
}

CATALOGS: dict[str, dict[str, str]] = {"en": EN}


def _language() -> str:
    candidates = [os.environ.get("LYRESBIRD_LANG", "")]
    candidates += os.environ.get("LANGUAGE", "").split(":")
    candidates += [os.environ.get(k, "") for k in ("LC_ALL", "LC_MESSAGES", "LANG")]
    for c in candidates:
        c = c.split(".")[0].split("@")[0]
        for code in (c, c.split("_")[0]):
            if code in CATALOGS:
                return code
    return "en"


LANGUAGE = _language()
_catalog = CATALOGS[LANGUAGE]


def tr(key: str, **values) -> str:
    """Text for `key` in the current language (English if missing), with `values` filled in."""
    text = _catalog.get(key) or EN[key]
    return text.format(**values) if values else text
