"""Lyresbird user interface (PySide6).

Flow: on start the source panel opens → clicking a row starts the recording, the panel closes and a recording icon
stays in the top bar (or a small recording window if there is no tray) → Stop → "Saved" window. When idle (no
window, no recording) the app quits.

Single instance: a local socket ($XDG_RUNTIME_DIR/lyresbird.sock) and a lock file next to it (.lock, flock). The
process holding the lock is the single instance; a second launch sends "show" (from the menu) or "shortcut"
(--shortcut, keyboard shortcut) over the socket and exits. If two launches race, the one that can't get the lock
sends its command as soon as the socket is ready.
- show: the panel opens / comes to the front; if a recording is running the recording window is shown (the
  recording does not stop).
- shortcut: if a recording is running it stops it and shows the finish window; otherwise like show. A second
  shortcut within 1 s is ignored (pressing the key twice does not start a second recording or process).
- view: opens the waveform viewer for a file (`lyresbird FILE`).
With LYRESBIRD_TEST_CHANNEL=1 the same socket also accepts status queries and click commands for tests.

Environment variables: LYRESBIRD_SOCKET (socket path), LYRESBIRD_THEME (light|dark), LYRESBIRD_TRAY=none (do not
use the top bar icon), LYRESBIRD_PERSISTENT=1 (do not quit when idle; tests), LYRESBIRD_OPENER_LOG (Play / Open
folder write to this file instead of opening; tests).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import socket
from pathlib import Path
import signal
import subprocess
import sys
import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QFontMetrics
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import settings, theme
from .app_icons import IconFinder, prepare_theme
from .converter_process import Converter
from .levels import LevelMeter
from .recorder_process import RecorderProcess
from .tray import LabelledTrayIcon
from .watcher import SourceWatcher
from .windows import (SILENCE_DBFS, ErrorWindow, FinishWindow, QuestionWindow, RecordingWindow, SourcePanel,
                      clock_text)
from .. import APP_ID, APP_NAME
from ..i18n import tr
from ..names import NameError_, move_to_trash, rename, restore_from_trash, size_text
from ..paths import recordings_dir, socket_path
from ..wav import WavError, inspect_wav

# Top bar menu (labelled icon) ids
M_STOP, M_SOURCE, M_STATE, M_QUESTION, M_WINDOW, M_FOLDER = 1, 3, 4, 5, 6, 7
RECENT_COUNT = 3
RECORDING_EXTENSIONS = (".wav", ".mp3", ".flac")
SHORTCUT_INTERVAL = 1.0   # s: a second shortcut within this time is ignored


class Controller(QObject):
    def __init__(self, app: QApplication, folder: Path, system_output: str | None, launch_token: bool = False):
        super().__init__()
        self.app = app
        self.folder = folder
        self.system_output = system_output
        self.test_channel = os.environ.get("LYRESBIRD_TEST_CHANNEL") == "1"
        self.persistent = os.environ.get("LYRESBIRD_PERSISTENT") == "1"
        self.dark = theme.system_is_dark()
        theme.apply(app, self.dark)
        prepare_theme()
        self.icon_finder = IconFinder()
        self._last_scan = 0.0
        self._length_cache: dict[tuple, float | None] = {}
        self.trash: tuple[Path, Path] | None = None   # (path in Trash, original path)
        self.last_message: dict = {}
        self.settings = settings.load()
        self.converter: Converter | None = None
        # The lossless file (wav/flac) moved to Trash when switching to MP3, and its format. The format is kept
        # separately: if the Trash already has the same name, Qt appends a number ("X.wav-20211452"), so the
        # extension can't be trusted.
        self.lossless_trash: tuple[Path, str] | None = None
        self.last_conversion: dict = {}
        self._last_shortcut = -1e9
        self.last_shortcut: dict = {}
        self.launch_token = launch_token
        app.styleHints().colorSchemeChanged.connect(self._colors_changed)

        self.watcher = SourceWatcher(system_output)
        self.meter = LevelMeter(self)
        self.panel: SourcePanel | None = None
        self.recorder: RecorderProcess | None = None
        self.rec_info: dict = {}
        self.rec_window: RecordingWindow | None = None
        self.questions: dict[int, QuestionWindow] = {}
        self.finish: FinishWindow | None = None
        self.error: ErrorWindow | None = None
        self.viewer = None   # WaveformWindow (imported on first use: it needs numpy)
        self._last_audible: dict[str, float] = {}
        self._row_info: dict[str, object] = {}
        self._with_icon: set[str] = set()
        self._quitting = False
        self._panel_open_count = 0
        self.last_result: dict | None = None

        self.panel_timer = self._timer(250, self._refresh_panel)
        self.level_timer = self._timer(50, self._level_tick)
        self.second_timer = self._timer(500, self._recording_tick)
        self.signal_timer = self._timer(200, lambda: None)  # lets Python signal handlers run
        self.signal_timer.start()

        self.tray_wanted = os.environ.get("LYRESBIRD_TRAY") != "none"
        self.has_tray = self.tray_wanted and QSystemTrayIcon.isSystemTrayAvailable()
        self.labelled: LabelledTrayIcon | None = None
        self.tray_kind: str | None = None      # labelled / qt / window (while recording)
        self.tray_error: str | None = None
        self.menu = QMenu()
        self.act_time = QAction(tr("tray.recording", time="00:00"), self.menu, enabled=False)
        self.act_state = QAction("", self.menu, enabled=False, visible=False)
        self.act_question = QAction(tr("tray.show_question"), self.menu, visible=False,
                                    triggered=self._show_questions)
        self.act_window = QAction(tr("tray.open_window"), self.menu, triggered=self.show_recording_window)
        self.act_stop = QAction(tr("rec.stop"), self.menu, triggered=self.stop)
        self.act_folder = QAction(tr("tray.open_folder"), self.menu, triggered=lambda: self._open(self.folder))
        self.menu.addAction(self.act_stop)
        self.menu.addSeparator()
        for a in (self.act_time, self.act_state, self.act_question, self.act_window, self.act_folder):
            self.menu.addAction(a)
        self.tray = None
        if self.has_tray:
            self.tray = QSystemTrayIcon(theme.recording_icon(), self)
            self.tray.setContextMenu(self.menu)
            self.tray.activated.connect(self._tray_activated)

        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._connection)
        app.aboutToQuit.connect(self._shutdown)

    def _timer(self, ms: int, f) -> QTimer:
        t = QTimer(self)
        t.setInterval(ms)
        t.timeout.connect(f)
        return t

    # --- single instance / test channel -------------------------------------------------------------
    def listen(self) -> bool:
        path = socket_path()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        QLocalServer.removeServer(path)  # socket left over from an earlier crashed instance
        return self.server.listen(path)

    def _connection(self) -> None:
        while self.server.hasPendingConnections():
            s = self.server.nextPendingConnection()
            s.readyRead.connect(lambda s=s: self._request(s))
            s.disconnected.connect(s.deleteLater)

    def _request(self, s: QLocalSocket) -> None:
        while s.canReadLine():
            text = bytes(s.readLine()).decode(errors="replace").strip()
            try:
                j = json.loads(text) if text.startswith("{") else {"command": text}
            except json.JSONDecodeError:
                j = {"command": ""}
            try:
                reply = self._command(j)
            except Exception as e:  # a test channel error must not bring the app down
                reply = {"error": f"{type(e).__name__}: {e}"}
            s.write((json.dumps(reply, ensure_ascii=False) + "\n").encode())
            s.flush()

    def _command(self, j: dict) -> dict:
        k = j.get("command")
        if k == "show":
            self.show(j.get("token") or None)
            return {"ok": True}
        if k == "shortcut":
            return self.shortcut(j.get("token") or None)
        if k == "view":
            if j.get("token"):
                os.environ["XDG_ACTIVATION_TOKEN"] = j["token"]
            self.show_viewer(Path(j["path"]))
            return {"ok": True}
        if not self.test_channel:
            return {"error": "unknown command"}
        if k == "status":
            return self.status()
        if k == "choose":
            w = self.panel.rows.get(str(j["key"])) if self.panel else None
            if j["key"] == "system" and self.panel:
                w = self.panel.system_row
            if w is None or not self.panel.isVisible():
                return {"error": "no such row"}
            from PySide6.QtTest import QTest
            QTest.mouseClick(w, Qt.MouseButton.LeftButton, pos=w.rect().center())
            return {"ok": True}
        if k == "stop":
            if self.rec_window and self.rec_window.isVisible():
                self.rec_window.stop_button.click()
            else:
                self.act_stop.trigger()
            return {"ok": True}
        if k == "answer":
            p = self.questions.get(int(j["no"]))
            if p is None:
                return {"error": "no such question"}
            (p.yes_button if j["yes"] else p.no_button).click()
            return {"ok": True}
        if k == "close_panel":
            if self.panel:
                self.panel.close()
            return {"ok": True}
        if k == "finish_button":
            if not self.finish:
                return {"error": "no finish window"}
            {"play": self.finish.play_button, "folder": self.finish.folder_button,
             "delete": self.finish.delete_button, "undo": self.finish.undo_button,
             "close": self.finish.title_bar.close_button}[j["button"]].click()
            return {"ok": True}
        if k == "finish_file":   # a finish window for an existing WAV (long conversion tests)
            if self.recorder is not None or self.finish is not None:
                return {"error": "busy"}
            if self.panel:
                self.panel.hide()
                self.panel_timer.stop()
                self.watcher.stop()
                self._sync_meters()
            self._recording_finished({"path": j["path"], "seconds": j.get("seconds", 0), "valid_wav": True})
            return {"ok": True}
        if k == "name_focus":
            if not self.finish:
                return {"error": "no finish window"}
            if j.get("value"):
                self.finish.name_edit.setFocus()
                self.finish.name_edit.end(False)
            else:
                self.finish.play_button.setFocus()
            return {"ok": True}
        if k == "choose_format":
            if not self.finish:
                return {"error": "no finish window"}
            self.finish.picker.buttons[j["format"]].click()
            return {"ok": True}
        if k == "type_name":
            if not self.finish:
                return {"error": "no finish window"}
            self.finish.name_edit.setFocus()
            self.finish.name_edit.setText(j["name"])
            if j.get("finish", True):
                self.finish.name_edit.returnPressed.emit()
            return {"ok": True}
        if k == "mouse_leave":   # the mouse left the window (offscreen the cursor stays where it last clicked)
            for w in self._windows():
                QApplication.sendEvent(w, QEvent(QEvent.Type.Leave))
            return {"ok": True}
        if k == "recent":
            if not self.panel or j["index"] >= len(self.panel.recent_rows):
                return {"error": "no such recent recording"}
            from PySide6.QtTest import QTest
            w = self.panel.recent_rows[j["index"]]
            QTest.mouseClick(w, Qt.MouseButton.LeftButton, pos=w.rect().center())
            return {"ok": True}
        if k == "tray_click":
            self._labelled_clicked(int(j["id"]))
            return {"ok": True}
        if k == "mouse_over_list":
            if self.panel:
                self.panel.mouse_override = j.get("value")   # True/False: simulate the mouse, None: real mouse
            return {"ok": True}
        if k == "close_error":
            if self.error:
                self.error.ok_button.click()
            return {"ok": True}
        if k == "recording_window":
            self.show_recording_window()
            return {"ok": True}
        if k == "theme":
            self.dark = j["theme"] == "dark"
            theme.apply(self.app, self.dark)
            for w in self._windows():
                w.update()
            return {"ok": True}
        if k == "grab":
            return self._grab(j["target"], j["path"])
        if k.startswith("viewer_"):
            return self._viewer_command(k, j)
        if k == "quit":
            QTimer.singleShot(0, self.quit)
            return {"ok": True}
        return {"error": "unknown command"}

    def _grab(self, target: str, path: str) -> dict:
        if target == "menu":
            self.menu.ensurePolished()
            self.menu.adjustSize()
            w = self.menu
        elif target == "question":
            w = next(iter(self.questions.values()), None)
        else:
            w = {"panel": self.panel, "recording": self.rec_window, "finish": self.finish,
                 "error": self.error, "viewer": self.viewer}.get(target)
        if w is None:
            return {"error": f"no {target}"}
        w.ensurePolished()
        if w.layout():
            w.layout().activate()
        pm = w.grab()
        ok = pm.save(path)
        elided = []
        from .windows import ElidedLabel
        for e in w.findChildren(ElidedLabel):
            if e.isVisible() and e.is_elided():
                elided.append(e.full_text())
        return {"ok": ok, "size": [pm.width(), pm.height()], "elided_texts": elided}

    def _viewer_command(self, k: str, j: dict) -> dict:
        v = self.viewer
        if v is None:
            return {"error": "no viewer"}
        if k == "viewer_click":   # click the wave at a time (s) or at a fraction of its width
            from PySide6.QtCore import QPoint
            from PySide6.QtTest import QTest
            x = v.view.x_of(float(j["seconds"])) if "seconds" in j else float(j["fraction"]) * v.view.width()
            x = int(round(min(max(x, 0), v.view.width() - 1)))
            QTest.mouseClick(v.view, Qt.MouseButton.LeftButton, pos=QPoint(x, v.view.wave_rect().height() // 2))
            return {"ok": True, "time": v.view.time_at(x)}
        if k == "viewer_double_click":
            from PySide6.QtCore import QPoint
            from PySide6.QtTest import QTest
            QTest.mouseDClick(v.view, Qt.MouseButton.LeftButton, pos=QPoint(v.view.width() // 2, 20))
            return {"ok": True}
        if k == "viewer_key":
            from PySide6.QtTest import QTest
            key = {"space": Qt.Key.Key_Space, "left": Qt.Key.Key_Left, "right": Qt.Key.Key_Right,
                   "home": Qt.Key.Key_Home}[j["key"]]
            QTest.keyClick(v, key)
            return {"ok": True}
        if k == "viewer_wheel":   # wheel steps at a fraction of the width; shift / horizontal pans
            from PySide6.QtCore import QPoint, QPointF
            from PySide6.QtGui import QWheelEvent
            x = float(j.get("fraction", 0.5)) * v.view.width()
            steps = float(j.get("steps", 1))
            horizontal = bool(j.get("horizontal"))
            delta = QPoint(int(-120 * steps), 0) if horizontal else QPoint(0, int(120 * steps))
            mods = Qt.KeyboardModifier.ShiftModifier if j.get("shift") else Qt.KeyboardModifier.NoModifier
            pos = QPointF(x, 30)
            t0 = time.perf_counter()
            e = QWheelEvent(pos, v.view.mapToGlobal(pos), QPoint(0, 0), delta, Qt.MouseButton.NoButton, mods,
                            Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(v.view, e)
            v.view.repaint()   # paint now, so the time includes drawing the new view
            return {"ok": True, "ms": round((time.perf_counter() - t0) * 1000, 2), "view": [v.view.start, v.view.span]}
        if k == "viewer_hover":
            from PySide6.QtCore import QPoint
            from PySide6.QtTest import QTest
            QTest.mouseMove(v.view, QPoint(int(float(j["fraction"]) * v.view.width()), 40))
            v.view.hover_x = float(j["fraction"]) * v.view.width()   # offscreen: no real pointer
            v.view.update()
            return {"ok": True, "time": v.view.time_at(v.view.hover_x)}
        if k == "viewer_button":
            {"play": v.play_button, "all": v.all_button, "close": v.title_bar.close_button,
             "folder": v.folder_button, "other": v.other_button, "new": v.new_button}[j["button"]].click()
            return {"ok": True}
        if k == "viewer_resize":
            v.resize(int(j["width"]), int(j["height"]))
            QApplication.processEvents()
            return {"ok": True, "size": [v.width(), v.height()]}
        if k == "viewer_render_times":
            times = list(v.view.render_times)
            v.view.render_times.clear()
            return {"ok": True, "times": times}
        return {"error": "unknown command"}

    def _windows(self):
        return [w for w in (self.panel, self.rec_window, self.finish, self.error, self.viewer,
                            *self.questions.values()) if w]

    def status(self) -> dict:
        rows = []
        if self.panel:
            for k, w in self.panel.rows.items():
                rows.append({"key": k, "app": w.app.full_text(), "title": w.title.full_text(),
                             "dbfs": self.meter.dbfs(k), "dim": w.dim})
        rec = None
        if self.recorder is not None:
            rec = {k: v for k, v in self.rec_info.items() if k != "started_at"}
            rec["elapsed"] = round(time.monotonic() - self.rec_info.get("started_at", time.monotonic()), 2)
            rec["recorder_pid"] = self.recorder.pid
        f = self.finish
        return {
            "pid": os.getpid(), "dark": self.dark,
            "panel_open": bool(self.panel and self.panel.isVisible()), "rows": rows,
            "system_row": ({"title": self.panel.system_row.title.full_text(), "dbfs": self.meter.dbfs("system")}
                           if self.panel else None),
            "empty_text_visible": bool(self.panel and self.panel.isVisible() and self.panel.empty.isVisible()),
            "meter_processes": self.meter.process_count, "watcher_running": self.watcher.running,
            "has_tray": self.has_tray, "tray_visible": bool(self.tray and self.tray.isVisible()),
            "menu": [a.text() for a in self.menu.actions() if a.isVisible() and a.text()],
            "recording": rec, "recording_window_visible": bool(self.rec_window and self.rec_window.isVisible()),
            "recording_window_state": (self.rec_window.state_label.text()
                                       if self.rec_window and self.rec_window.state_label.isVisible() else None),
            "questions": sorted(self.questions), "finish_visible": bool(f and f.isVisible()),
            "finish_notes": [e.text() for e in f.notes] if f else [],
            "error": self.error.message.text() if self.error and self.error.isVisible() else None,
            "panel_open_count": self._panel_open_count, "last_result": self.last_result,
            "panel_order": list(self.panel.order) if self.panel else [],
            "panel_icons": ({k: k in self._with_icon for k in self.panel.rows} if self.panel else {}),
            "recent": ([[w.path.name, w.length.text()] for w in self.panel.recent_rows]
                       if self.panel and self.panel.recent_section.isVisible() else []),
            "finish": ({"path": str(f.path), "name": f.name_edit.text(), "info": f.info.text(),
                        "message": f.message.text() if f.message.isVisible() else None,
                        "deleted": f.deleted, "strip": f.strip.isVisible(),
                        "closing": {"mouse": f.mouse_inside, "editing": f.editing(),
                                    "timer": f.timer.remainingTime(), "focus": f.name_edit.hasFocus()},
                        "buttons": [b.text() for b in (f.delete_button, f.folder_button, f.play_button)],
                        "format": f.picker.selected(), "extension": f.ext_label.text(),
                        "converting": f.converting,
                        "conversion_text": f.convert_text.text() if f.convert_box.isVisible() else None,
                        "name_elided": f.name_edit.is_elided(), "name_tooltip": f.name_edit.toolTip(),
                        "close_enabled": f.title_bar.close_button.isEnabled()} if f else None),
            "converter_pid": self.converter.pid if self.converter else 0,
            "last_conversion": self.last_conversion, "setting_format": self.settings.get("format"),
            "lossless_trash": str(self.lossless_trash[0]) if self.lossless_trash else None,
            "last_shortcut": self.last_shortcut, "launch_token": self.launch_token,
            "tray_kind": self.tray_kind, "tray_error": self.tray_error,
            "tray_label": self.labelled.label if self.labelled else None,
            "tray_menu": ([m.get("text") for m in self.labelled.menu if not m.get("separator")]
                          if self.labelled else None),
            "tray_read_by": self.labelled.read_by if self.labelled else None,
            "tray_helper_pid": self.labelled.pid if self.labelled else 0,
            "active_window": next((type(w).__name__ for w in self._windows() if w.isActiveWindow()), None),
            "last_message": self.last_message,
            "viewer": self.viewer.status_dict() if self.viewer else None,
        }

    # --- visibility ---------------------------------------------------------------------------------
    def show(self, token: str | None = None) -> None:
        """Second launch: bring the open window to the front. On Wayland, focus needs the launcher's activation
        token (XDG_ACTIVATION_TOKEN); Qt reads this environment variable in requestActivate."""
        if token:
            os.environ["XDG_ACTIVATION_TOKEN"] = token
        if self.recorder is not None:
            self.show_recording_window()
            return
        if self.finish is not None and self.finish.converting:
            self._raise(self.finish)   # the finish window does not close before the conversion ends
            return
        if self.finish is not None:
            self.finish.close()
        if self.error is not None:
            self.error.close()
        self.show_panel()

    def shortcut(self, token: str | None = None) -> dict:
        """Keyboard shortcut: if recording, stop (the finish window opens); otherwise open the panel / bring it
        to the front. A second press within SHORTCUT_INTERVAL is ignored."""
        now = time.monotonic()
        if now - self._last_shortcut < SHORTCUT_INTERVAL:
            self.last_shortcut = {"action": "ignored", "token": bool(token)}
            return {"ok": True, "action": "ignored"}
        self._last_shortcut = now
        if token:
            os.environ["XDG_ACTIVATION_TOKEN"] = token
        if self.recorder is not None:
            action = "already_finishing" if self.rec_info.get("state") == "finishing" else "stop"
            self.stop()
        elif self.finish is not None and self.finish.converting:
            action = "converting"
            if token or self.finish.isActiveWindow():
                self._raise(self.finish)
            else:
                self._remap(self.finish)
        else:
            action = "panel"
            was_open = bool(self.panel and self.panel.isVisible())
            self.show()
            if was_open and not token and not self.panel.isActiveWindow():
                # A GNOME custom shortcut launches its command without an activation token, so an open window
                # gets no focus, but a newly mapped one does. Map the panel again.
                self._remap(self.panel)
                action = "panel_remapped"
        self.last_shortcut = {"action": action, "token": bool(token)}
        return {"ok": True, "action": action}

    def _remap(self, w) -> None:
        w.hide()
        QApplication.processEvents()
        self._raise(w)

    def _raise(self, w) -> None:
        if w.isMinimized():
            w.showNormal()
        w.show()
        w.raise_()
        w.activateWindow()

    def show_panel(self) -> None:
        if self.panel is None:
            self.panel = SourcePanel(self.folder)
            self.panel.setWindowIcon(theme.app_icon())
            self.panel.source_chosen.connect(self.source_chosen)
            self.panel.recent_chosen.connect(lambda p: self.show_viewer(Path(p), play=True))
            self.panel.closed.connect(self._panel_closed)
        try:
            self.watcher.start()
        except Exception as e:
            self._show_error(tr("error.no_sources"), str(e))
            return
        self._panel_open_count += 1
        self._raise(self.panel)
        self._refresh_panel()  # after it is visible, in the same event loop turn: rows are filled in the first frame
        self.panel_timer.start()
        self.level_timer.start()

    def _panel_closed(self) -> None:
        self._last_audible.clear()
        self.panel_timer.stop()
        self.watcher.stop()
        self._sync_meters()
        self.quit_if_idle()

    def _sync_meters(self, panel_rows: list | None = None) -> None:
        """Level metering only while the panel or a question window is open."""
        wanted = {}
        if self.panel and self.panel.isVisible() and panel_rows is not None:
            for r in panel_rows:
                if r.target:
                    wanted[r.key] = (r.target, r.system)
        for no, p in self.questions.items():
            if p.isVisible() and p.serial is not None:
                wanted[f"question{no}"] = (str(p.serial), False)
        self.meter.sync(wanted)
        if not wanted:
            self.level_timer.stop()
        elif not self.level_timer.isActive():
            self.level_timer.start()

    def _refresh_panel(self) -> None:
        if not self.panel or not self.panel.isVisible():
            return
        system = self.watcher.system_row()
        rows = self.watcher.rows()
        self._row_info = {r.key: r for r in rows}
        now = time.monotonic()
        audible = {r.key for r in rows if not r.paused and now - self._last_audible.get(r.key, now) <= 1.5}
        icons = {}
        self._with_icon = set()
        for r in rows:
            icon, key = self.icon_finder.find(r.props)
            icons[r.key] = (icon, key)
            if icon is not None:
                self._with_icon.add(r.key)
        self.panel.update_rows(system, rows, audible, icons)
        if now - self._last_scan > 2.0:
            self._last_scan = now
            self.panel.set_recent(self._recent())
        self._sync_meters([system, *rows])

    def _recent(self) -> list:
        try:
            files = [(f.stat().st_mtime, f) for f in self.folder.iterdir()
                     if f.suffix.lower() in RECORDING_EXTENSIONS and not f.name.startswith(".") and f.is_file()]
        except OSError:
            return []
        result = []
        for _, f in sorted(files, key=lambda x: x[0], reverse=True)[:RECENT_COUNT]:
            try:
                st = f.stat()
            except OSError:
                continue
            key = (str(f), st.st_mtime, st.st_size)
            if key not in self._length_cache:
                self._length_cache[key] = file_length(f)
            result.append((f, self._length_cache[key]))
        return result

    def _level_tick(self) -> None:
        now = time.monotonic()
        if self.panel and self.panel.isVisible():
            for k, w in [("system", self.panel.system_row), *self.panel.rows.items()]:
                db = self.meter.dbfs(k)
                self._last_audible.setdefault(k, now)  # a new row does not look dim until its first measurement
                if db is not None and db > SILENCE_DBFS:
                    self._last_audible[k] = now
                info = self._row_info.get(k)
                dim = bool(info and info.paused) or now - self._last_audible.get(k, -1e9) > 1.5
                w.bar.set_level(db, dim)
                if k != "system":
                    w.set_dim(dim)
        for no, p in self.questions.items():
            p.bar.set_level(self.meter.dbfs(f"question{no}"), False)
        self.meter.decay()

    # --- recording ----------------------------------------------------------------------------------
    def source_chosen(self, key: str) -> None:
        if self.recorder is not None:
            return
        row = self.panel.system_row if key == "system" else self.panel.rows.get(key)
        name = row.app.full_text() if row else key
        title = row.title.full_text() if row else ""
        self.rec_info = {"key": key, "name": name, "title": "" if title == tr("common.unknown_title") else title,
                         "state": "starting", "started_at": time.monotonic(), "path": None, "warning": None}
        if self.viewer is not None:
            # The viewer's own playback must not end up in the recording ("All system audio" records the output):
            # it is stopped before the recorder starts, and stays off until the recording ends.
            self.viewer.set_recording(True)
        self.recorder = RecorderProcess(key, self.folder, self.system_output, self)
        self.recorder.started.connect(self._started)
        self.recorder.event.connect(self._recorder_event)
        self.recorder.answered.connect(self._answer_arrived)
        self.recorder.finished.connect(self._recording_finished)
        self.recorder.failed.connect(self._recorder_failed)
        try:
            self.recorder.start()
        except OSError as e:
            self.recorder = None
            self._show_error(tr("error.no_folder"), f"{self.folder}: {e}", back_to_panel=True)
            return
        # the panel closes; metering and the watcher stop (no idle quit, because a recording is running)
        self.panel.hide()
        self.panel_timer.stop()
        self.watcher.stop()
        self._sync_meters()
        self._start_tray()
        self._recording_tick()
        self.second_timer.start()

    # --- top bar icon -------------------------------------------------------------------------------
    def _start_tray(self) -> None:
        """First the item with a time label; failing that Qt's tray icon (no label); failing that the window."""
        self.tray_error = None
        if not self.tray_wanted:
            self._tray_fallback("not wanted")
            return
        self.tray_kind = "starting"
        self.labelled = LabelledTrayIcon(self)
        self.labelled.ready.connect(self._labelled_ready)
        self.labelled.failed.connect(self._tray_fallback)
        self.labelled.clicked.connect(self._labelled_clicked)
        self.labelled.activated.connect(self.show_recording_window)
        self.labelled.start()

    def _labelled_ready(self) -> None:
        self.tray_kind = "labelled"
        self._recording_tick()

    def _tray_fallback(self, reason: str) -> None:
        if self.labelled is not None:
            self.tray_error = reason
            self.labelled.deleteLater()
            self.labelled = None
        if self.recorder is None:
            return
        if self.tray is not None:
            self.tray_kind = "qt"
            self.tray.show()
        else:
            self.tray_kind = "window"
            if self.rec_window:
                self.rec_window.has_tray = False
            self.show_recording_window()
        self._recording_tick()

    def _labelled_clicked(self, item: int) -> None:
        {M_STOP: self.stop, M_QUESTION: self._show_questions, M_WINDOW: self.show_recording_window,
         M_FOLDER: lambda: self._open(self.folder)}.get(item, lambda: None)()

    def _tray_menu(self, state: str | None) -> list[dict]:
        finishing = self.rec_info.get("state") == "finishing"
        m = [{"id": M_STOP, "text": tr("rec.finishing") if finishing else tr("rec.stop"), "enabled": not finishing},
             {"separator": True},
             {"id": M_SOURCE, "text": self._source_text()[:80], "enabled": False}]
        if state:
            m.append({"id": M_STATE, "text": state, "enabled": False})
        if self.questions:
            m.append({"id": M_QUESTION, "text": self.act_question.text(), "enabled": True})
        m += [{"id": M_WINDOW, "text": tr("tray.open_window"), "enabled": True},
              {"id": M_FOLDER, "text": tr("tray.open_folder"), "enabled": True}]
        return m

    def _started(self, b: dict) -> None:
        self.rec_info["path"] = b.get("path")
        self.rec_info["state"] = "recording"
        self._recording_tick()

    def _recorder_event(self, e: dict) -> None:
        kind = e.get("type")
        if kind == "closed":
            self.rec_info["state"] = "waiting"
        elif kind == "attached":
            self.rec_info["state"] = "recording"
            if e.get("title"):
                self.rec_info["title"] = e["title"]
            self._close_question(e.get("candidate"))
        elif kind == "question":
            self._open_question(e)
        elif kind in ("rejected", "kept"):
            self._close_question(e.get("no"))
        elif kind == "dropped":
            for no, p in list(self.questions.items()):
                if p.serial == e.get("serial"):
                    self._close_question(no)
        elif kind == "limit":
            self.rec_info["warning"] = tr("rec.limit_reached")
        elif kind == "guard":
            self.rec_info["warning"] = tr("rec.guard_stopped")
        self._recording_tick()

    def _answer_arrived(self, a: dict) -> None:
        if a.get("applied"):
            self._close_question(a.get("no"))

    def _open_question(self, e: dict) -> None:
        no = int(e["no"])
        if no in self.questions:
            return
        props = {"application.name": e.get("app") or ""}
        try:   # the candidate's node properties (for the icon); if not found, look up by app name only
            from ..sources import pw_dump   # questions are rare: one-off read (~0.1 s)
            props = next((n.get("info", {}).get("props", {}) for n in pw_dump()
                          if str((n.get("info", {}).get("props", {}) or {}).get("object.serial"))
                          == str(e.get("serial"))), props)
        except Exception:
            pass
        p = QuestionWindow(e, self.icon_finder.find(props)[0])
        p.setWindowIcon(theme.app_icon())
        p.answered.connect(self._question_answered)
        self.questions[no] = p
        self._raise(p)
        self._sync_meters()

    def _question_answered(self, no: int, yes: bool) -> None:
        p = self.questions.get(no)
        if p:
            p.lock()
        if self.recorder:
            self.recorder.answer(no, yes)

    def _close_question(self, no) -> None:
        if no is None:
            return
        p = self.questions.pop(int(no), None)
        if p:
            p.close()
            p.deleteLater()
        self._sync_meters()

    def _show_questions(self) -> None:
        for p in self.questions.values():
            self._raise(p)
        self._sync_meters()

    def _source_text(self) -> str:
        name, title = self.rec_info.get("name", ""), self.rec_info.get("title", "")
        return f"{name} — {title}" if title else name

    def _recording_tick(self) -> None:
        if self.recorder is None:
            return
        elapsed = time.monotonic() - self.rec_info["started_at"]
        s = self.rec_info.get("state")
        state = {"waiting": tr("rec.state_waiting"), "finishing": tr("rec.state_finishing"),
                 "starting": tr("rec.state_starting")}.get(s)
        warning = self.rec_info.get("warning")
        if warning:
            state = warning
        fm = QFontMetrics(self.menu.font())
        self.act_time.setText(fm.elidedText(tr("tray.recording", time=clock_text(elapsed)) + " · "
                                            + self._source_text(), Qt.TextElideMode.ElideRight, 340))
        self.act_state.setText(state or "")
        self.act_state.setVisible(bool(state))
        self.act_question.setText(tr("tray.show_question") if len(self.questions) == 1
                                  else tr("tray.show_questions", count=len(self.questions)))
        self.act_question.setVisible(bool(self.questions))
        self.act_stop.setEnabled(s != "finishing")
        tooltip = tr("tray.tooltip", time=clock_text(elapsed), source=self._source_text()) + (
            f"\n{state}" if state else "")
        if self.tray:
            self.tray.setToolTip(tooltip)
        if self.labelled is not None:
            self.labelled.update(clock_text(elapsed), tooltip, self._tray_menu(state))
        if self.rec_window and self.rec_window.isVisible():
            self.rec_window.set_state(elapsed, self._source_text(), state, warning=s == "waiting" or bool(warning))

    def show_recording_window(self) -> None:
        if self.recorder is None:
            return
        if self.rec_window is None:
            self.rec_window = RecordingWindow(self.tray_kind in ("labelled", "qt", "starting"))
            self.rec_window.setWindowIcon(theme.app_icon())
            self.rec_window.stop_requested.connect(self.stop)
        self._recording_tick()
        self._raise(self.rec_window)
        self._recording_tick()

    def _tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show_recording_window()

    def stop(self) -> None:
        if self.recorder is None or self.rec_info.get("state") == "finishing":
            return
        self.rec_info["state"] = "finishing"
        if self.rec_window:
            self.rec_window.finishing()
        self._recording_tick()
        self.recorder.stop()

    def _clear_recording(self) -> None:
        self.second_timer.stop()
        for no in list(self.questions):
            self._close_question(no)
        if self.tray:
            self.tray.hide()
        if self.labelled is not None:
            self.labelled.stop()
            self.labelled.deleteLater()
            self.labelled = None
        self.tray_kind = None
        if self.rec_window:
            self.rec_window.has_tray = True  # so that it can close
            self.rec_window.close()
            self.rec_window.deleteLater()
            self.rec_window = None
        if self.recorder:
            self.recorder.deleteLater()
        self.recorder = None
        self._sync_meters()
        if self.viewer is not None:
            self.viewer.set_recording(False)

    def _recording_finished(self, result: dict) -> None:
        warning = self.rec_info.get("warning")
        self.last_result = result
        self._clear_recording()
        if self._quitting:
            self.app.quit()
            return
        try:
            size = size_text(os.path.getsize(result["path"]))
        except OSError:
            size = "?"
        self.trash = None
        self.lossless_trash = None
        self.last_conversion = {}
        valid = bool(result.get("valid_wav", True)) and os.path.exists(result.get("path", ""))
        fmt = self.settings.get("format", "wav") if valid else "wav"
        self.finish = FinishWindow(result, size, warning, fmt=fmt)
        self.finish.setWindowIcon(theme.app_icon())
        self.finish.format_chosen.connect(self._choose_format)
        self.finish.play.connect(lambda: self.show_viewer(self.finish.path, play=True))
        self.finish.open_folder.connect(lambda: self._show_in_folder(self.finish.path))
        self.finish.rename_requested.connect(self._rename)
        self.finish.delete.connect(self._delete)
        self.finish.undo.connect(self._undo)
        self.finish.closed.connect(self._finish_closed)
        self._raise(self.finish)
        if fmt != "wav":   # the last chosen format is applied automatically (recordings are always captured as WAV)
            self._choose_format(fmt, save=False)

    # --- finish: format (WAV / MP3 / FLAC) ----------------------------------------------------------
    def _choose_format(self, fmt: str, save: bool = True) -> None:
        if save and fmt in settings.FORMATS:
            self.settings["format"] = fmt
            settings.save(self.settings)
        if not self.finish or self.converter is not None or self.finish.deleted:
            return
        current_path = self.finish.path
        current = current_path.suffix.lstrip(".").lower()
        if fmt == current:
            self.finish.conversion_done(None, None)
            return
        target = current_path.with_suffix("." + fmt)
        old = None
        if current in ("wav", "flac"):
            source, action = current_path, ("delete" if fmt in ("wav", "flac") else "trash")
        else:
            # from MP3 to a lossless format: from the original (WAV/FLAC) file moved to Trash
            original, original_fmt = self.lossless_trash or (None, None)
            if original is None or not original.exists():
                self.last_conversion = {"format": fmt, "error": "no original"}
                self.finish.conversion_done(None, None, tr("finish.no_original", format=fmt.upper()), error=True)
                return
            if original_fmt == fmt:
                self._restore_original(original, target, current_path)
                return
            source, action, old = original, "delete", current_path
        self._start_conversion(source, target, fmt, action, old)

    def _restore_original(self, original: Path, target: Path, mp3: Path) -> None:
        """MP3 → original format: put the original file back from Trash (no conversion), move the MP3 to Trash."""
        candidate, n = target, 2
        while candidate.exists():
            candidate, n = target.with_name(f"{target.stem}_{n}{target.suffix}"), n + 1
        try:
            restore_from_trash(original, candidate)
            mp3_trash = move_to_trash(mp3)
        except (NameError_, OSError) as e:
            self.last_conversion = {"format": target.suffix[1:], "error": str(e)}
            self.finish.conversion_done(None, None, tr("finish.restore_failed", error=e), error=True)
            return
        self.lossless_trash = None
        self._path_changed(mp3, candidate)
        self.last_conversion = {"format": candidate.suffix[1:], "path": str(candidate), "method": "from_trash",
                                "old": str(mp3_trash)}
        self.finish.conversion_done(candidate, size_text(candidate.stat().st_size))

    def _start_conversion(self, source: Path, target: Path, fmt: str, action: str, old: Path | None) -> None:
        self.converter = Converter(source, target, fmt, action, old, self)
        self.converter.progress.connect(self._conversion_progress)
        self.converter.finished.connect(self._conversion_finished)
        self.converter.failed.connect(self._conversion_failed)
        self.last_conversion = {"format": fmt, "started": time.monotonic()}
        self.finish.conversion_started(fmt)
        self.converter.start()

    def _conversion_progress(self, ratio: float, stage: str) -> None:
        if self.finish:
            if ratio >= 0:
                self.finish.conversion_progress(ratio, stage or None)
            elif stage:
                self.finish.conversion_progress(self.finish.convert_bar.value() / 1000, stage)

    def _clear_converter(self) -> Converter | None:
        c, self.converter = self.converter, None
        if c is not None:
            c.deleteLater()
        return c

    def _conversion_finished(self, j: dict) -> None:
        c = self._clear_converter()
        new = Path(j["path"])
        old_path = self.finish.path if self.finish else None
        src = j.get("source") or ""
        if src.startswith("trash:") and c is not None:
            # switched to MP3: the original is in Trash
            self.lossless_trash = (Path(src[len("trash:"):]), c.source.suffix.lstrip(".").lower())
        elif src == "deleted" and c is not None and self.lossless_trash and self.lossless_trash[0] == c.source:
            self.lossless_trash = None           # back to a lossless format from the original in Trash
        self.last_conversion = dict(j, elapsed=round(time.monotonic() - self.last_conversion.get(
            "started", time.monotonic()), 2))
        if old_path is not None:
            self._path_changed(old_path, new)
        if self.finish:
            self.finish.conversion_done(new, size_text(j.get("size") or new.stat().st_size))
        if self._quitting:
            self.app.quit()

    def _conversion_failed(self, message: str, detail: str, cancelled: bool) -> None:
        self._clear_converter()
        self.last_conversion = {"error": message, "detail": detail, "cancelled": cancelled,
                                "format": self.last_conversion.get("format")}
        if self._quitting:
            self.app.quit()
            return
        if self.finish:
            kept = self.finish.path.suffix.lstrip(".").upper()
            self.finish.conversion_done(None, None, tr("finish.file_kept", message=message, format=kept), error=True)

    def _path_changed(self, old: Path, new: Path) -> None:
        if self.last_result and self.last_result.get("path") == str(old):
            self.last_result["path"] = str(new)
        if self.viewer is not None:
            self.viewer.path_changed(old, new)

    # --- waveform viewer ----------------------------------------------------------------------------
    def show_viewer(self, path: Path, play: bool = False) -> None:
        if self.viewer is None:
            from .waveform_window import WaveformWindow
            self.viewer = WaveformWindow()
            self.viewer.setWindowIcon(theme.app_icon())
            self.viewer.closed.connect(self._viewer_closed)
            self.viewer.open_folder_requested.connect(self._show_in_folder)
            self.viewer.other_player_requested.connect(self._open)
            self.viewer.new_recording_requested.connect(self.show_panel)
        self.viewer.set_recording(self.recorder is not None)
        if play:
            self.viewer.play_file(path)
        else:
            self.viewer.open(path)
        self._raise(self.viewer)
        self.viewer.view.setFocus()

    def _viewer_closed(self) -> None:
        if self.viewer is not None:
            self.viewer.deleteLater()
        self.viewer = None
        self.quit_if_idle()

    # --- finish: name, delete, undo -----------------------------------------------------------------
    def _rename(self, new: str) -> None:
        if not self.finish:
            return
        old = self.finish.path
        try:
            target = rename(old, new)
        except NameError_ as e:
            self.last_message = {"kind": "name", "error": str(e), "code": e.code}
            self.finish.rename_result(None, str(e), error=True)
            return
        except OSError as e:
            self.last_message = {"kind": "name", "error": str(e)}
            self.finish.rename_result(None, tr("finish.rename_failed", error=e.strerror or e), error=True)
            return
        self._path_changed(old, target)
        self.last_message = {"kind": "name", "path": str(target)}
        self.finish.rename_result(target, tr("finish.renamed") if target != old else "")

    def _delete(self) -> None:
        if not self.finish:
            return
        original = self.finish.path
        try:
            trashed = move_to_trash(original)
        except OSError as e:
            self.last_message = {"kind": "delete", "error": str(e)}
            self.finish.rename_result(None, str(e), error=True)
            return
        self.trash = (trashed, original)
        self.last_message = {"kind": "delete", "trash": str(trashed)}
        self.finish.show_deleted()
        if self.viewer is not None:
            self.viewer.file_deleted(original)

    def _undo(self) -> None:
        if not self.finish or not self.trash:
            return
        trashed, original = self.trash
        try:
            restore_from_trash(trashed, original)
        except (NameError_, OSError) as e:
            self.last_message = {"kind": "undo", "error": str(e)}
            self.finish.strip_text.setText(tr("finish.restore_failed", error=e))
            return
        self.trash = None
        self.last_message = {"kind": "undo", "path": str(original)}
        self.finish.show_restored()
        if self.viewer is not None:
            self.viewer.file_restored(original)

    def _show_in_folder(self, path: Path) -> None:
        """Opens the folder in the file manager with the file selected (org.freedesktop.FileManager1.ShowItems)."""
        log = os.environ.get("LYRESBIRD_OPENER_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as f:
                f.write("show:" + str(path) + "\n")
            return
        try:
            from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage
            i = QDBusInterface("org.freedesktop.FileManager1", "/org/freedesktop/FileManager1",
                               "org.freedesktop.FileManager1", QDBusConnection.sessionBus())
            token = os.environ.get("XDG_ACTIVATION_TOKEN", "")
            reply = i.call("ShowItems", [QUrl.fromLocalFile(str(path)).toString()], token)
            if reply.type() != QDBusMessage.MessageType.ErrorMessage:
                self.last_message = {"kind": "folder", "method": "ShowItems"}
                return
            error = reply.errorMessage()
        except Exception as e:
            error = str(e)
        self.last_message = {"kind": "folder", "method": "folder", "error": error}
        self._open(path.parent)

    def _finish_closed(self) -> None:
        # A deleted file stays in Trash (it can be restored from there too); after switching to MP3 the original
        # file stays in Trash as well.
        self.trash = None
        self.lossless_trash = None
        if self.finish:
            self.finish.deleteLater()
        self.finish = None
        self.quit_if_idle()

    def _recorder_failed(self, message: str, detail: str) -> None:
        started = self.rec_info.get("path") is not None
        if self.recorder and self.recorder.running():
            # an error line arrived but the process may still be running: do not wait for it, clean up
            self.recorder.stop()
        self._clear_recording()
        if self._quitting:
            self.app.quit()
            return
        self._show_error(message, detail, back_to_panel=not started)

    def _show_error(self, message: str, detail: str = "", back_to_panel: bool = False) -> None:
        if self.error:
            self.error.close()
        self.error = ErrorWindow(message, detail)
        self.error.setWindowIcon(theme.app_icon())

        def closed():
            self.error = None
            if back_to_panel:
                self.show_panel()
            else:
                self.quit_if_idle()
        self.error.closed.connect(closed)
        self._raise(self.error)

    def _open(self, path: Path) -> None:
        log = os.environ.get("LYRESBIRD_OPENER_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as f:
                f.write(str(path) + "\n")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # --- life cycle ---------------------------------------------------------------------------------
    def _colors_changed(self, *_):
        if os.environ.get("LYRESBIRD_THEME"):
            return
        self.dark = theme.system_is_dark()
        theme.apply(self.app, self.dark)

    def quit_if_idle(self) -> None:
        # when called from a close event the window still counts as visible: check one event loop turn later
        QTimer.singleShot(0, self._quit_if_idle_now)

    def _quit_if_idle_now(self) -> None:
        if self.persistent or self.recorder is not None:
            return
        if any(w.isVisible() for w in self._windows()):
            return
        self.app.quit()

    def quit(self) -> None:
        """SIGTERM / tests: finish a recording cleanly, cancel a conversion (the WAV stays in place), then quit."""
        self._quitting = True
        if self.recorder is not None:
            self.stop()
        elif self.converter is not None:
            self.converter.cancel()
        else:
            self.app.quit()

    def _shutdown(self) -> None:
        self.panel_timer.stop()
        self.level_timer.stop()
        self.meter.stop_all()
        self.watcher.stop()
        if self.recorder is not None and self.recorder.running():
            self.recorder.stop()
            self.recorder.p.closeWriteChannel()
            self.recorder.p.waitForFinished(8000)
        if self.converter is not None:
            self.converter.cancel(wait_ms=5000)
        if self.viewer is not None and self.viewer.player is not None:
            self.viewer.player.close()
        self.server.close()
        QLocalServer.removeServer(socket_path())


def file_length(f: Path) -> float | None:
    """Length for the recent list: WAV from the header, FLAC from STREAMINFO, others with ffprobe (cached)."""
    try:
        if f.suffix.lower() == ".wav":
            return inspect_wav(f).duration_seconds
        if f.suffix.lower() == ".flac":
            with open(f, "rb") as d:
                b = d.read(42)
            if b[:4] == b"fLaC" and len(b) >= 26:
                x = int.from_bytes(b[18:26], "big")
                rate, samples = x >> 44, x & ((1 << 36) - 1)
                if rate and samples:
                    return samples / rate
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                           capture_output=True, text=True, timeout=3)
        return float(r.stdout.strip())
    except (WavError, OSError, AttributeError, ValueError, subprocess.SubprocessError):
        return None


def send_to_instance(j: dict, timeout: float = 1.5) -> dict | None:
    """Sends a command to the running instance (plain AF_UNIX; fast, without a QApplication). None if none runs."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(socket_path())
        s.sendall((json.dumps(j, ensure_ascii=False) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            part = s.recv(4096)
            if not part:
                break
            data += part
        return json.loads(data or b"{}")
    except (OSError, ValueError):
        return None
    finally:
        s.close()


def single_instance_lock(command: dict, wait: float = 10.0) -> int | None:
    """Returns an fd if it gets the lock (this process becomes the single instance). If someone else holds the
    lock (it is starting right now), sends the command to it once its socket is ready and returns None."""
    path = socket_path() + ".lock"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)   # not inherited (O_CLOEXEC): the recorder doesn't hold it
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            pass
        if send_to_instance(command, 0.5) is not None:
            os.close(fd)
            return None
        if time.monotonic() > deadline:
            os.close(fd)
            print("Warning: couldn't reach the running instance.", file=sys.stderr)
            return None
        time.sleep(0.05)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="lyresbird", description="Record audio from any app on Linux.")
    ap.add_argument("--recordings-dir", type=Path, default=None,
                    help="where recordings are saved (default: the Music folder, in a Lyresbird subfolder)")
    ap.add_argument("--system-output", help="node.name of the output used for 'All system audio' "
                                            "(default: the default output)")
    ap.add_argument("--shortcut", action="store_true",
                    help="keyboard shortcut: stop a running recording, otherwise open / raise the source panel")
    ap.add_argument("--version", action="store_true", help="print the version and exit")
    ap.add_argument("file", nargs="?", type=Path, help="open this recording (WAV, MP3 or FLAC) in the waveform viewer")
    a, qt_args = ap.parse_known_args(argv)
    if a.version:
        from .. import __version__
        print(f"{APP_NAME} {__version__}")
        return 0

    # When GNOME launches from the menu it passes an activation token in the environment; it is forwarded to the
    # running instance so the window really comes to the front on Wayland (without one the compositor only marks
    # the window as wanting attention).
    token = os.environ.get("XDG_ACTIVATION_TOKEN") or os.environ.get("DESKTOP_STARTUP_ID") or ""
    command = {"command": "shortcut" if a.shortcut else "show", "token": token}
    if a.file is not None:
        command = {"command": "view", "path": str(a.file.expanduser().resolve()), "token": token}
    if send_to_instance(command) is not None:   # an instance runs: forward and exit
        return 0
    lock = single_instance_lock(command)
    if lock is None:
        return 0

    # The app id must be set BEFORE QApplication: Qt registers with the portal under this name while it starts.
    # Set later, the connection has already been associated without an id by an earlier portal call.
    QApplication.setDesktopFileName(APP_ID)
    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    os.environ.setdefault("LYRESBIRD_TRAY_TITLE", APP_NAME)
    os.environ.setdefault("LYRESBIRD_TRAY_TOOLTIP", tr("tray.tooltip_idle"))

    folder = (a.recordings_dir or recordings_dir()).expanduser().resolve()
    c = Controller(app, folder, a.system_output, launch_token=bool(token))
    c._lock = lock
    if not c.listen():
        print("Warning: couldn't open the single-instance socket:", c.server.errorString(), file=sys.stderr)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: QTimer.singleShot(0, c.quit))
    if a.file is not None:
        c.show_viewer(Path(command["path"]))
    elif a.shortcut:
        c.shortcut(None)   # shortcut while closed: the panel opens; a second press right after is ignored
        c.last_shortcut["first_launch"] = True
    else:
        c.show_panel()
    return app.exec()
