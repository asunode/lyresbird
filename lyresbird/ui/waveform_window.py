"""Waveform viewer: see a recording and listen from any point.

The wave area is dark in both themes: thin vertical lines whose height is the loudness and whose colour is the
brightness of the sound at that moment (deep sounds purple, then pink, red, orange, the brightest yellow), a bright
middle line and a soft glow. Silent parts are a flat line. Below is a time ruler; above, the file name, length and
format.

Use: Play / Pause (or Space); click the wave to play from there; ← / → jump 5 s; the mouse wheel zooms at the
pointer, Shift+wheel (or a sideways wheel) moves, double-click or "Show all" shows the whole recording. While the
pointer is over the wave its time is shown.

The analysis (waveform.py) runs in a background thread and the wave fills in as it is ready; playback runs in a
separate process (player_process.py).
"""
from __future__ import annotations

import os
from pathlib import Path
import threading
import time

import numpy as np
from PySide6.QtCore import QEvent, QLineF, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QScrollBar, QSizePolicy, QWidget

from . import theme
from .player_process import PlayerProcess
from .windows import ElidedLabel, Window, button, clock_text, duration_text, is_dark, set_tone, sub_label
from .. import waveform as wf
from ..i18n import tr

STEP = 3                      # px between line centres
MIN_WIDTH = 580
SILENCE = 10 ** (-50 / 20)    # peak below −50 dBFS counts as silent (flat line)
RULER_H = 22
JUMP = 5.0                    # s for ← / →
EDGE = 6                      # px: resize grip at the window edges
WAVE_BG_TOP, WAVE_BG_MID = QColor("#100d18"), QColor("#06050a")
LUT = wf.palette(64)
COLORS = [QColor(int(r), int(g), int(b)) for r, g, b in LUT]


def clock_fine(seconds: float, step: float) -> str:
    """Ruler / pointer time: M:SS, with tenths when the step is below a second."""
    if step >= 1:
        return clock_text(seconds)
    seconds = max(0.0, seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m:02d}:{s:04.1f}"


def nice_step(px_per_second: float, min_px: float = 84) -> float:
    for s in (0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200):
        if s * px_per_second >= min_px:
            return s
    return 7200


def lighter(c: QColor, amount: float) -> QColor:
    return QColor(int(c.red() + (255 - c.red()) * amount), int(c.green() + (255 - c.green()) * amount),
                  int(c.blue() + (255 - c.blue()) * amount))


class WaveView(QWidget):
    seek_requested = Signal(float)
    view_changed = Signal()
    show_all_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setToolTip(tr("viewer.wave_tooltip"))
        self.analysis: wf.Analysis | None = None
        self.duration = 0.0
        self.start = 0.0              # s: left edge of the view
        self.span = 0.0               # s: visible length (0: everything)
        self.position = 0.0
        self.playing = False
        self.hover_x: float | None = None
        self.message = ""             # shown in the middle while there is no wave (errors, reading)
        self._cache_key = None
        self._cache: QImage | None = None
        self.last_render_ms = 0.0
        self.gain = 1.0                 # display scaling of the last drawing (see waveform.display_gain)
        self.render_times: list[float] = []

    # --- geometry ------------------------------------------------------------------------------------
    def wave_rect(self) -> QRectF:
        return QRectF(0, 0, self.width(), max(10, self.height() - RULER_H))

    def visible(self) -> tuple[float, float]:
        span = self.span or self.duration
        return self.start, max(span, 1e-6)

    def time_at(self, x: float) -> float:
        start, span = self.visible()
        return min(max(start + x / max(self.width(), 1) * span, 0.0), self.duration)

    def x_of(self, t: float) -> float:
        start, span = self.visible()
        return (t - start) / span * self.width()

    def min_span(self) -> float:
        bs = self.analysis.block_seconds if self.analysis else 0.01
        return min(self.duration, max(0.5, self.width() / STEP * bs / 2))

    def zoomed(self) -> bool:
        return bool(self.span) and self.span < self.duration - 1e-6

    def set_view(self, start: float, span: float) -> None:
        if self.duration <= 0:
            return
        if span <= 0:
            span = self.duration   # 0 means "everything"
        span = min(max(span, self.min_span()), self.duration)
        if span >= self.duration - 1e-6:
            start, span = 0.0, 0.0
        else:
            start = min(max(start, 0.0), self.duration - span)
        if (start, span) != (self.start, self.span):
            self.start, self.span = start, span
            self.update()
            self.view_changed.emit()

    def zoom_at(self, x: float, steps: float) -> None:
        start, span = self.visible()
        t = start + x / max(self.width(), 1) * span
        new = span * (0.8 ** steps)
        self.set_view(t - x / max(self.width(), 1) * min(max(new, self.min_span()), self.duration), new)

    def pan(self, steps: float) -> None:
        if self.zoomed():
            self.set_view(self.start + steps * self.span * 0.1, self.span)

    def show_all(self) -> None:
        self.set_view(0.0, 0.0)

    def set_position(self, pos: float, playing: bool) -> None:
        self.position, self.playing = pos, playing
        if playing and self.zoomed() and not (self.start <= pos <= self.start + self.span):
            self.set_view(pos - self.span * 0.05, self.span)   # keep the play line in view (page on)
        self.update()

    # --- events --------------------------------------------------------------------------------------
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.duration > 0:
            self.setFocus()
            self.seek_requested.emit(self.time_at(e.position().x()))
            e.accept()
        else:
            super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.show_all_requested.emit()
            e.accept()

    def mouseMoveEvent(self, e):
        self.hover_x = e.position().x() if self.duration > 0 else None
        self.update()

    def leaveEvent(self, e):
        self.hover_x = None
        self.update()

    def wheelEvent(self, e):
        d = e.angleDelta()
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if d.x() and not d.y():
            self.pan(-d.x() / 120)
        elif shift:
            self.pan(-(d.y() or d.x()) / 120)
        elif d.y():
            self.zoom_at(e.position().x(), d.y() / 120)
        e.accept()

    # --- drawing -------------------------------------------------------------------------------------
    def _render(self, w: int, h: int, dpr: float) -> QImage:
        t0 = time.perf_counter()
        img = QImage(int(w * dpr), int(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0.0, WAVE_BG_TOP)
        g.setColorAt(0.5, WAVE_BG_MID)
        g.setColorAt(1.0, WAVE_BG_TOP)
        p.fillRect(QRectF(0, 0, w, h), g)
        mid = h / 2
        a = self.analysis
        count = max(1, w // STEP)
        drawn = 0
        if a is not None and self.duration > 0:
            peak, rms, hue, ready = a.snapshot()
            total = a.total_blocks or ready
            start, span = self.visible()
            bs = a.block_seconds
            cp, cr, ch, valid = wf.columns(peak, rms, hue, ready, max(total, ready), start / bs,
                                           span / bs / count, count)
            amp = mid - 8
            xs = (np.arange(count) + 0.5) * (w / count)
            loud = valid & (cp >= SILENCE)     # silence is judged on the real level, before the scaling below
            # scaled to the loudest peak so far: a quiet recording fills the area too (the picture only)
            self.gain = wf.display_gain(a.top / 65535.0)
            cp = np.minimum(cp * self.gain, 1.0)
            cr = np.minimum(cr * self.gain, 1.0)
            bucket = np.minimum((ch * 63 + 0.5).astype(np.int32), 63)
            # glow: the same lines, wide and soft, on a quarter-size layer scaled up
            gw, gh = max(1, w // 4), max(1, h // 4)
            glow = QImage(gw, gh, QImage.Format.Format_ARGB32_Premultiplied)
            glow.fill(Qt.GlobalColor.transparent)
            gp = QPainter(glow)
            gp.setRenderHint(QPainter.RenderHint.Antialiasing)
            gp.scale(gw / w, gh / h)
            for b in np.unique(bucket[loud]):
                sel = np.flatnonzero(loud & (bucket == b))
                c = QColor(COLORS[b])
                c.setAlphaF(0.30)
                gp.setPen(QPen(c, STEP * 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                gp.drawLines([QLineF(xs[i], mid - cp[i] * amp, xs[i], mid + cp[i] * amp) for i in sel])
            # a faint glow along the middle line
            if valid.any():
                last = np.flatnonzero(valid)[-1]
                gp.setPen(QPen(QColor(255, 255, 255, 22), 4))
                gp.drawLine(QPointF(0, mid), QPointF(xs[last] + STEP, mid))
            gp.end()
            p.save()
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(QRectF(0, 0, w, h), glow)
            p.restore()
            # the lines: outer (peak) and a slightly brighter core (rms), each in its own colour
            lw = max(1.0, STEP * 0.42)
            for b in np.unique(bucket[loud]):
                sel = np.flatnonzero(loud & (bucket == b))
                c = QColor(COLORS[b])
                c.setAlphaF(0.80)
                p.setPen(QPen(c, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
                p.drawLines([QLineF(xs[i], mid - cp[i] * amp, xs[i], mid + cp[i] * amp) for i in sel])
                core = lighter(COLORS[b], 0.16)
                p.setPen(QPen(core, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLines([QLineF(xs[i], mid - max(cr[i], cp[i] * 0.15) * amp, xs[i],
                                    mid + max(cr[i], cp[i] * 0.15) * amp) for i in sel])
            drawn = int(valid.sum())
            # middle line: bright where there is sound (in its colour), dimmer over silence; dotted where unread
            half = w / count / 2
            for b in np.unique(bucket[loud]):
                sel = np.flatnonzero(loud & (bucket == b))
                p.setPen(QPen(lighter(COLORS[b], 0.55), 1.0))
                p.drawLines([QLineF(xs[i] - half, mid, xs[i] + half, mid) for i in sel])
            quiet = np.flatnonzero(valid & ~loud)
            if len(quiet):
                p.setPen(QPen(QColor(205, 196, 235, 190), 1.0))
                p.drawLines([QLineF(xs[i] - half, mid, xs[i] + half, mid) for i in quiet])
            unread = np.flatnonzero(~valid & (xs < self.x_of(self.duration)))
            if len(unread):
                p.setPen(QPen(QColor(255, 255, 255, 46), 1, Qt.PenStyle.DotLine))
                p.drawLine(QPointF(xs[unread[0]] - half, mid), QPointF(xs[unread[-1]] + half, mid))
        p.end()
        self.last_render_ms = (time.perf_counter() - t0) * 1000
        self.render_times.append(self.last_render_ms)
        del self.render_times[:-200]
        self._drawn = drawn
        return img

    def paintEvent(self, _):
        c = theme.colors(is_dark())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.wave_rect()
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        a = self.analysis
        ready = a.blocks if a else -1
        key = (self.width(), self.height(), self.devicePixelRatioF(), self.start, self.span, ready,
               a.total_blocks if a else None, self.duration, id(a))
        if key != self._cache_key or self._cache is None:
            self._cache = self._render(int(r.width()), int(r.height()), self.devicePixelRatioF())
            self._cache_key = key
        p.save()
        p.setClipPath(path)
        p.drawImage(r.topLeft(), self._cache)
        start, span = self.visible()
        if self.duration > 0:
            # play line
            x = self.x_of(self.position)
            if -2 <= x <= r.width() + 2:
                p.setPen(QPen(QColor(255, 255, 255, 235), 1.6))
                p.drawLine(QPointF(x, 0), QPointF(x, r.height()))
                tri = QPainterPath()
                tri.moveTo(x - 5, 0)
                tri.lineTo(x + 5, 0)
                tri.lineTo(x, 6)
                tri.closeSubpath()
                p.fillPath(tri, QColor(255, 255, 255, 235))
            # pointer time
            if self.hover_x is not None and self.hover_x <= r.width():
                hx = self.hover_x
                p.setPen(QPen(QColor(255, 255, 255, 90), 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(hx, 0), QPointF(hx, r.height()))
                text = clock_fine(self.time_at(hx), nice_step(r.width() / span))
                fm = QFontMetrics(self.font())
                tw, th = fm.horizontalAdvance(text) + 12, fm.height() + 4
                bx = min(max(hx - tw / 2, 4), r.width() - tw - 4)
                box = QRectF(bx, 8, tw, th)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(20, 18, 30, 220))
                p.drawRoundedRect(box, 5, 5)
                p.setPen(QColor("#f4f0ff"))
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
        if self.message:
            p.setPen(QColor(235, 230, 250, 210))
            p.drawText(r.adjusted(16, 0, -16, 0), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       self.message)
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 20), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        # ruler
        if self.duration > 0:
            pps = r.width() / span
            step = nice_step(pps)
            fm = QFontMetrics(self.font())
            y0 = r.bottom() + 3
            first = int(start // step)
            p.setPen(QPen(QColor(c["dim"]), 1))
            last_right = -1e9
            k = first
            while True:
                t = k * step
                x = (t - start) * pps
                if x > self.width() + 1:
                    break
                if x >= -1:
                    p.drawLine(QPointF(x, y0), QPointF(x, y0 + 5))
                    label = clock_fine(t, step)
                    lw = fm.horizontalAdvance(label)
                    lx = min(max(x - lw / 2, 0), self.width() - lw)
                    if lx > last_right + 10:   # never let labels touch (the last one is pushed in from the edge)
                        p.drawText(QPointF(lx, y0 + 5 + fm.ascent()), label)
                        last_right = lx + lw
                hx = x + step / 2 * pps
                if 0 <= hx <= self.width():
                    p.drawLine(QPointF(hx, y0), QPointF(hx, y0 + 2.5))
                k += 1
        p.end()


class Legend(QWidget):
    """low ▬▬▬ high: the colour scale."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setToolTip(tr("viewer.legend_tooltip"))
        self.low, self.high = tr("viewer.low"), tr("viewer.high")

    def sizeHint(self):
        fm = QFontMetrics(self.font())
        return QSize(fm.horizontalAdvance(self.low) + fm.horizontalAdvance(self.high) + 72, fm.height() + 4)

    def paintEvent(self, _):
        c = theme.colors(is_dark())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fm = QFontMetrics(self.font())
        lw = fm.horizontalAdvance(self.low)
        hw = fm.horizontalAdvance(self.high)
        y = self.height() / 2
        p.setPen(QColor(c["dim"]))
        base = y + fm.ascent() / 2 - 1
        p.drawText(QPointF(0, base), self.low)
        p.drawText(QPointF(self.width() - hw, base), self.high)
        bar = QRectF(lw + 8, y - 3, self.width() - lw - hw - 16, 6)
        g = QLinearGradient(bar.left(), 0, bar.right(), 0)
        for pos, (r, gg, b) in wf.STOPS:
            g.setColorAt(pos, QColor(r, gg, b))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawRoundedRect(bar, 3, 3)
        p.end()


def link_button(text: str) -> QPushButton:
    """A small flat text button (secondary actions)."""
    b = QPushButton(text)
    b.setObjectName("link")
    b.setFixedHeight(24)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


class WaveformWindow(Window):
    """The waveform window: also where recordings are played (Saved > Play, a Recent recordings row)."""
    open_folder_requested = Signal(object)     # Path
    other_player_requested = Signal(object)    # Path
    new_recording_requested = Signal()
    POLL_MS = 100
    TICK_MS = 33

    def __init__(self):
        super().__init__(tr("viewer.title"), 860)
        self.setMinimumWidth(MIN_WIDTH)
        self.setMaximumWidth(16_777_215)
        self.setMinimumHeight(300)
        self.setMouseTracking(True)
        self.title_bar.setMouseTracking(True)
        self.title_bar.installEventFilter(self)
        # the title is the file name: elided in the middle so the extension stays visible
        self.title_bar.title.hide()
        self.name = ElidedLabel("", middle=True)
        self.name.setObjectName("title")
        self.title_bar.layout().insertWidget(2, self.name, 1)
        self.title_bar.set_marker(theme.dot(theme.colors(is_dark())["accent"], 12))
        self.new_button = link_button(tr("viewer.new_recording"))
        self.new_button.setToolTip(tr("viewer.new_recording_tooltip"))
        self.new_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.new_button.clicked.connect(self.new_recording_requested)
        self.title_bar.layout().insertWidget(3, self.new_button)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.info = sub_label("", wrap=False)
        top.addWidget(self.info, 1)
        self.status = sub_label("", wrap=False)
        top.addWidget(self.status)
        self.other_button = link_button(tr("viewer.other_player"))
        self.other_button.setToolTip(tr("viewer.other_player_tooltip"))
        self.other_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.other_button.clicked.connect(self._other_player)
        top.addWidget(self.other_button)
        self.body.addLayout(top)

        self.view = WaveView()
        self.body.addWidget(self.view, 1)
        self.scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.scroll.setObjectName("viewer")
        self.scroll.setFixedHeight(10)
        self.scroll.hide()
        self.scroll.valueChanged.connect(self._scrolled)
        self.body.addWidget(self.scroll)

        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        set_tone(self.message, "warning")
        self.message.hide()
        self.body.addWidget(self.message)

        self.play_button = button(tr("viewer.play"), "primary")
        self.play_button.setFixedWidth(max(96, self.play_button.sizeHint().width()))
        self.play_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.play_button.clicked.connect(self.toggle)
        self.position_label = sub_label("", wrap=False)
        self.legend = Legend()
        self.all_button = button(tr("viewer.show_all"))
        self.all_button.setToolTip(tr("viewer.show_all_tooltip"))
        self.all_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.all_button.clicked.connect(self.view.show_all)
        self.folder_button = button(tr("viewer.open_folder"))
        self.folder_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.folder_button.clicked.connect(lambda: self.path and self.open_folder_requested.emit(self.path))
        row = QHBoxLayout()
        row.setContentsMargins(0, 2, 0, 0)
        row.setSpacing(10)
        row.addWidget(self.play_button)
        row.addWidget(self.position_label)
        row.addStretch(1)
        row.addWidget(self.legend)
        row.addSpacing(6)
        row.addWidget(self.all_button)
        row.addWidget(self.folder_button)
        self.body.addLayout(row)

        self.view.seek_requested.connect(self.seek_and_play)
        self.view.view_changed.connect(self._view_changed)
        self.view.show_all_requested.connect(self.view.show_all)

        self.path: Path | None = None
        self.analysis: wf.Analysis | None = None
        self.error_code: str | None = None
        self.removed = False
        self.recording = False
        self.player: PlayerProcess | None = None
        self.player_error: str | None = None
        self.opened_at = 0.0
        self.first_wave_at: float | None = None
        self.analysed_at: float | None = None
        self._stat = None
        self._loader: threading.Thread | None = None
        self._pending: tuple | None = None    # (token, analysis | WaveformError) from the loader thread
        self._resume: tuple | None = None     # (position, play, view) to apply once the length is known
        self._token = 0
        self.poll = QTimer(self)
        self.poll.timeout.connect(self._poll)
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._tick)
        self.file_timer = QTimer(self)
        self.file_timer.timeout.connect(self._check_file)
        self.resize(860, 400)
        self._update_controls()

    # --- opening -------------------------------------------------------------------------------------
    def play_file(self, path: Path) -> None:
        """Saved > Play or a Recent recordings row: show the file and play it. The file already shown keeps its
        place (from the start again only if it had played to the end)."""
        path = Path(path)
        if self.path == path and self.error_code is None and not self.removed and self.analysis is not None:
            if not (self.player and self.player.playing):
                self.toggle()
            return
        self.open(path, play=True)

    def state(self) -> tuple[float, bool, tuple[float, float] | None]:
        """(position, playing, (start, span) if zoomed): kept across a rename, a conversion or Undo."""
        playing = bool(self.player and self.player.playing)
        pos = self.player.now() if playing else self.view.position
        return pos, playing, ((self.view.start, self.view.span) if self.view.zoomed() else None)

    def open(self, path: Path, play: bool = False, at: float = 0.0, view: tuple | None = None) -> None:
        path = Path(path)
        self._resume = (at, play, view)
        self._stop_analysis()
        self._token += 1
        token = self._token
        self.path = path
        self.name.set_full_text(path.name)
        self.setWindowTitle(path.name)
        self.analysis = None
        self.view.analysis = None
        self.view.duration = 0.0
        self.view.start = self.view.span = 0.0
        self.view.position = 0.0
        self._view_changed()   # a new file starts showing all of it: no scroll bar from the last one
        self.view.message = tr("viewer.analyzing", percent=0)
        self.error_code = None
        self.removed = False
        self.player_error = None
        self.message.hide()
        self.info.setText("")
        self.opened_at = time.monotonic()
        self.first_wave_at = self.analysed_at = None
        try:
            st = os.stat(path)
            self._stat = (st.st_size, st.st_mtime_ns)
        except OSError:
            self._stat = None

        def load():
            try:
                info = wf.probe(path)
                a = wf.Analysis(info)
                self._pending = (token, a)
                a.run()
            except wf.WaveformError as e:
                self._pending = (token, e)
        self._loader = threading.Thread(target=load, daemon=True, name="waveform-open")
        self._loader.start()
        if self.player is None or not self.player.running():
            self._start_player()
        self.player.open(path)
        self.poll.start(self.POLL_MS)
        self.file_timer.start(1000)
        self._update_controls()
        self.view.update()

    def _start_player(self) -> None:
        self.player = PlayerProcess(self)
        self.player.state.connect(self._player_state)
        self.player.ended.connect(lambda pos: self._player_state(False, pos))
        self.player.error.connect(self._player_error)

    def _stop_analysis(self) -> None:
        if self.analysis is not None:
            self.analysis.cancel()
        if isinstance(self._pending, tuple) and isinstance(self._pending[1], wf.Analysis):
            self._pending[1].cancel()

    def _poll(self) -> None:
        pending = self._pending
        if pending and pending[0] == self._token:
            item = pending[1]
            if isinstance(item, wf.WaveformError):
                self._pending = None
                self._show_error(item.code, item.detail, item.detail if item.code == "no_ffmpeg" else "")
                self.poll.stop()
                return
            if item is not self.analysis:
                self.analysis = item
                self.view.analysis = item
                self.view.duration = item.duration or 0.0
                self._update_info()
                self._apply_resume()
        a = self.analysis
        if a is None:
            return
        if a.blocks and self.first_wave_at is None:
            self.first_wave_at = time.monotonic()
        if a.done:
            self.poll.stop()
            self.analysed_at = time.monotonic()
            if a.error is not None and a.error.code != "cancelled":
                if a.blocks == 0:
                    self._show_error(a.error.code, a.error.detail)
                else:
                    self._show_message(tr(f"viewer.error.{a.error.code}", format=self._format_name()))
            self.view.duration = a.duration or self.view.duration
            self.view.message = ""
            self._update_info()
            self._apply_resume()
        else:
            self.view.message = "" if a.blocks else tr("viewer.analyzing", percent=0)
        self.status.setText("" if a.done else tr("viewer.analyzing", percent=int(a.progress() * 100)))
        self._update_controls()
        self.view.update()

    def _apply_resume(self) -> None:
        """Once the length is known: go back to the kept place and view, and play if asked to."""
        if self._resume is None or self.view.duration <= 0:
            return
        at, play, view = self._resume
        self._resume = None
        at = min(max(at, 0.0), self.view.duration)
        if view is not None:
            self.view.set_view(*view)
        if play and self.can_play():
            if at >= self.view.duration - 0.05:
                at = 0.0
            self.player.play(at)
            self.view.set_position(at, True)
        else:
            self.view.set_position(at, False)
            if at > 0 and self.player is not None:
                self.player.seek(at)

    def _format_name(self) -> str:
        if self.analysis is not None:
            return self.analysis.info.format_name
        return (self.path.suffix.lstrip(".").upper() if self.path else "") or "?"

    def _update_info(self) -> None:
        a = self.analysis
        if a is None:
            return
        i = a.info
        length = duration_text(a.duration or 0)
        ch = {1: tr("viewer.mono"), 2: tr("viewer.stereo")}.get(i.file_channels, tr("viewer.channels",
                                                                                   n=i.file_channels))
        if i.file_rate:
            rate = f"{i.file_rate / 1000:g}"
            text = tr("viewer.info_detail", length=length, format=i.format_name, rate=rate, channels=ch)
        else:
            text = tr("viewer.info", length=length, format=i.format_name)
        if a.done and a.error is None:   # the real (not the drawn) highest sample of the file
            db = wf.peak_dbfs(a.true_peak)
            text += "  ·  " + tr("viewer.peak", db="-inf" if db is None else f"{db:.1f}")
        self.info.setText(text)

    def _show_error(self, code: str, detail: str = "", fmt: str = "") -> None:
        self.error_code = code
        key = f"viewer.error.{code}" if f"viewer.error.{code}" in _keys() else "viewer.error.unreadable"
        text = tr(key, format=fmt or self._format_name())
        self.view.message = text
        if detail and code not in ("missing", "empty", "no_ffmpeg"):
            self._show_message(tr("error.details", details=detail))
        self.status.setText("")
        self._update_controls()
        self.view.update()

    def _show_message(self, text: str) -> None:
        self.message.setText(text)
        self.message.show()

    # --- playback ------------------------------------------------------------------------------------
    def can_play(self) -> bool:
        return (self.path is not None and self.error_code is None and not self.removed and not self.recording
                and self.player is not None and self.view.duration > 0)

    def toggle(self) -> None:
        if self.player is None:
            return
        if self.player.playing:
            self.player.pause()
        elif self.can_play():
            pos = self.view.position
            if pos >= self.view.duration - 0.05:
                pos = 0.0
            self.player.play(pos)
            self.view.set_position(pos, True)
        self._update_controls()

    def seek_and_play(self, t: float) -> None:
        if not self.can_play():
            self.view.set_position(t, False)
            return
        self.view.set_position(t, True)
        if self.player.playing:
            self.player.seek(t)
        else:
            self.player.play(t)
        self._update_controls()

    def jump(self, delta: float) -> None:
        if self.view.duration <= 0:
            return
        t = min(max((self.player.now() if self.player and self.player.playing else self.view.position) + delta, 0.0),
                self.view.duration)
        if self.player is not None and self.player.playing:
            self.player.seek(t)
            self.view.set_position(t, True)
        else:
            if self.player is not None:
                self.player.seek(t)
            self.view.set_position(t, False)
        self._update_controls()

    def stop_playback(self) -> None:
        """Synchronously stop the sound (a recording is about to start)."""
        if self.player is not None and self.player.playing:
            self.player.stop_now()
            self.view.set_position(self.player.position, False)
        self._update_controls()

    def set_recording(self, on: bool) -> None:
        if on:
            self.stop_playback()
        self.recording = on
        self.new_button.setEnabled(not on)
        if on:
            self._show_message(tr("viewer.recording"))
        elif self.message.text() == tr("viewer.recording"):
            self.message.hide()
        self._update_controls()

    def _player_state(self, playing: bool, pos: float) -> None:
        self.view.set_position(pos, playing)
        if playing and not self.tick.isActive():
            self.tick.start(self.TICK_MS)
        elif not playing:
            self.tick.stop()
        self._update_controls()

    def _player_error(self, code: str, detail: str) -> None:
        if self.player is None:
            return
        self.player_error = code
        if code == "missing" and self.path is not None and not self.path.exists():
            self._file_removed()
            return
        if code in ("missing", "empty", "unreadable", "unsupported", "no_ffmpeg", "decode_failed", "not_open"):
            self._update_controls()   # the file itself is the problem: the analysis shows it in the wave area
            return
        key = f"viewer.error.{code}" if f"viewer.error.{code}" in _keys() else "viewer.error.player"
        text = tr(key, format=self._format_name())
        self._show_message(text + (("\n" + tr("error.details", details=detail)) if detail else ""))
        if code == "player":   # the process is gone: a new one is started for the next Play
            self.player.deleteLater()
            self.player = None
            if self.path is not None:
                self._start_player()
                self.player.open(self.path)
        self.tick.stop()
        self._update_controls()

    def _tick(self) -> None:
        if self.player is not None and self.player.playing:
            self.view.set_position(min(self.player.now(), self.view.duration), True)
            self._update_position()
        else:
            self.tick.stop()

    def _check_file(self) -> None:
        if self.path is None:
            return
        try:
            st = os.stat(self.path)
            now = (st.st_size, st.st_mtime_ns)
        except OSError:
            now = None
        if now is None and not self.removed:
            self._file_removed()
        elif now is not None and self.removed:
            self.file_restored(self.path)   # it came back (for example Undo after Delete)
        elif now is not None and self._stat is not None and now != self._stat and self.analysis is not None \
                and self.analysis.done:
            pos, playing, view = self.state()
            self.open(self.path, playing, pos, view)   # changed on disk: read it again

    def _file_removed(self) -> None:
        self.removed = True
        if self.player is not None and self.player.playing:
            self.player.pause()
        self._show_message(tr("viewer.removed"))
        self._update_controls()

    def path_changed(self, old: Path, new: Path) -> None:
        """The controller renamed or converted the file shown here: show the new file at the same place, still
        playing if it was."""
        if self.path is None or self.path != Path(old):
            return
        pos, playing, view = self.state()
        self.open(Path(new), playing, pos, view)

    def file_deleted(self, path: Path) -> None:
        """Saved > Delete: the file is in Trash now."""
        if self.path is not None and self.path == Path(path) and not self.removed:
            self._file_removed()

    def file_restored(self, path: Path) -> None:
        """Saved > Undo (or the file came back): show it again where it was."""
        if self.path is not None and self.path == Path(path):
            _, _, view = self.state()
            self.open(self.path, False, self.view.position, view)

    def _other_player(self) -> None:
        if self.path is None:
            return
        if self.player is not None and self.player.playing:
            self.player.pause()
        self.other_player_requested.emit(self.path)

    # --- controls ------------------------------------------------------------------------------------
    def _update_controls(self) -> None:
        playing = bool(self.player and self.player.playing)
        self.play_button.setText(tr("viewer.pause") if playing else tr("viewer.play"))
        self.play_button.setEnabled(playing or self.can_play())
        self.all_button.setEnabled(self.view.zoomed())
        here = self.path is not None and not self.removed and self.error_code != "missing"
        self.folder_button.setEnabled(here)
        self.other_button.setEnabled(here)
        self._update_position()

    def _update_position(self) -> None:
        if self.view.duration > 0:
            self.position_label.setText(tr("viewer.position", position=clock_text(self.view.position),
                                           length=clock_text(self.view.duration)))
        else:
            self.position_label.setText("")

    def _view_changed(self) -> None:
        v = self.view
        if v.zoomed():
            self.scroll.blockSignals(True)
            scale = 1000
            self.scroll.setRange(0, int((v.duration - v.span) * scale))
            self.scroll.setPageStep(max(1, int(v.span * scale)))
            self.scroll.setSingleStep(max(1, int(v.span * scale * 0.1)))
            self.scroll.setValue(int(v.start * scale))
            self.scroll.blockSignals(False)
            self.scroll.show()
        else:
            self.scroll.hide()
        self.all_button.setEnabled(v.zoomed())

    def _scrolled(self, value: int) -> None:
        if self.view.zoomed():
            self.view.set_view(value / 1000, self.view.span)

    # --- window --------------------------------------------------------------------------------------
    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_Space:
            self.toggle()
        elif k == Qt.Key.Key_Left:
            self.jump(-JUMP)
        elif k == Qt.Key.Key_Right:
            self.jump(JUMP)
        elif k in (Qt.Key.Key_Home,):
            self.jump(-1e9)
        else:
            super().keyPressEvent(e)

    def _edges(self, pos) -> Qt.Edge:
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        edges = Qt.Edge(0)
        if x < EDGE:
            edges |= Qt.Edge.LeftEdge
        elif x > w - EDGE:
            edges |= Qt.Edge.RightEdge
        if y < EDGE:
            edges |= Qt.Edge.TopEdge
        elif y > h - EDGE:
            edges |= Qt.Edge.BottomEdge
        return edges

    @staticmethod
    def _cursor(edges) -> Qt.CursorShape:
        horizontal = bool(edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge))
        vertical = bool(edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge))
        if horizontal and vertical:
            tl_br = edges in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge)
            return Qt.CursorShape.SizeFDiagCursor if tl_br else Qt.CursorShape.SizeBDiagCursor
        if horizontal:
            return Qt.CursorShape.SizeHorCursor
        if vertical:
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.ArrowCursor

    def _try_resize(self, pos) -> bool:
        edges = self._edges(pos)
        if edges and self.windowHandle() is not None:
            self.windowHandle().startSystemResize(edges)
            return True
        return False

    def mouseMoveEvent(self, e):
        self.setCursor(self._cursor(self._edges(e.position().toPoint())))
        super().mouseMoveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._try_resize(e.position().toPoint()):
            e.accept()
            return
        super().mousePressEvent(e)

    def eventFilter(self, obj, event):
        if obj is self.title_bar and event.type() in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress):
            pos = self.title_bar.mapTo(self, event.position().toPoint())
            if event.type() == QEvent.Type.MouseMove:
                self.title_bar.setCursor(self._cursor(self._edges(pos)))
            elif event.button() == Qt.MouseButton.LeftButton and self._try_resize(pos):
                return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.view.set_view(self.view.start, self.view.span)   # keep within the zoom limits for the new width

    def closeEvent(self, e):
        self._stop_analysis()
        self.poll.stop()
        self.tick.stop()
        self.file_timer.stop()
        if self.player is not None:
            self.player.close()
            self.player = None
        super().closeEvent(e)

    # --- tests ---------------------------------------------------------------------------------------
    def status_dict(self) -> dict:
        a = self.analysis
        v = self.view
        return {
            "path": str(self.path) if self.path else None, "name": self.name.full_text(),
            "name_elided": self.name.is_elided(), "info": self.info.text(), "status": self.status.text(),
            "wave_message": v.message, "message": self.message.text() if self.message.isVisible() else None,
            "error": self.error_code, "removed": self.removed, "recording": self.recording,
            "duration": round(v.duration, 3), "blocks": a.blocks if a else 0,
            "peak_dbfs": (None if not a or wf.peak_dbfs(a.true_peak) is None else round(wf.peak_dbfs(a.true_peak), 2)),
            "gain": round(wf.display_gain(a.top / 65535.0), 3) if a else None,
            "total_blocks": a.total_blocks if a else None, "done": bool(a and a.done and self.analysed_at),
            "from_cache": bool(a and a.from_cache),
            "first_wave_s": round(self.first_wave_at - self.opened_at, 3) if self.first_wave_at else None,
            "analysis_s": round(self.analysed_at - self.opened_at, 3) if self.analysed_at else None,
            "playing": bool(self.player and self.player.playing), "position": round(v.position, 3),
            "player_position": round(self.player.now(), 3) if self.player else None,
            "player_pid": self.player.pid if self.player else 0, "player_error": self.player_error,
            "play_enabled": self.play_button.isEnabled(), "play_text": self.play_button.text(),
            "view": [round(v.start, 3), round(v.span, 3)], "zoomed": v.zoomed(),
            "scrollbar": self.scroll.isVisible(), "show_all_enabled": self.all_button.isEnabled(),
            "size": [self.width(), self.height()], "render_ms": round(v.last_render_ms, 2),
            "position_text": self.position_label.text(),
        }


def _keys():
    from ..i18n import EN
    return EN
