"""UI windows: source panel, recording window, question, finish, error.

Every window uses the `Window` base: frameless, rounded corners, one piece. The title area has the same colour as
the content; the title is written once, there. The window is dragged from the title area
(QWindow.startSystemMove: on Wayland the compositor moves it) and has a close button at the top right. Spacing,
font sizes and button layout are shared (theme.py). All text comes from i18n.py.
"""
from __future__ import annotations

import os
from pathlib import Path
import time

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QProgressBar,
                               QPushButton, QScrollArea, QSizePolicy, QStyle, QStyleOptionFrame, QVBoxLayout, QWidget)

from . import theme
from ..i18n import tr

SILENCE_DBFS = -50.0  # dBFS: below this counts as "silent"
MARGIN = 16           # window inner margin
SPACING = 10          # between items
CORNER = 12           # window corner radius
TITLE_H = 44          # title area height


def is_dark() -> bool:
    return bool(QApplication.instance().property("lyresbird_dark"))


def clock_text(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def duration_text(seconds: float) -> str:
    """"1 h 2 min 3 s"; zero parts are left out ("1 min", "1 h 5 s"); "0 s" if everything is zero."""
    seconds = int(round(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    parts = ([tr("time.hours", n=h)] * bool(h) + [tr("time.minutes", n=m)] * bool(m)
             + [tr("time.seconds", n=s)] * bool(s))
    return " ".join(parts) or tr("time.seconds", n=0)


def set_tone(w: QWidget, tone: str) -> None:
    """Sets the text colour by its theme name (dim / warning / error); QSS updates it when the theme changes."""
    if w.property("tone") == tone:
        return
    w.setProperty("tone", tone)
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


class ElidedLabel(QLabel):
    """Shortens text that does not fit with "…" at the end (or in the middle); the full text is in the tooltip."""

    def __init__(self, text: str = "", middle: bool = False, parent=None):
        super().__init__(parent)
        self._full = ""
        self._middle = middle
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        if text != self._full:
            self._full = text
            super().setText(text)  # for the height; drawing is elided in paintEvent
            self._tooltip()
            self.update()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._tooltip()

    def _short(self) -> str:
        mode = Qt.TextElideMode.ElideMiddle if self._middle else Qt.TextElideMode.ElideRight
        return QFontMetrics(self.font()).elidedText(self._full, mode, max(10, self.contentsRect().width()))

    def _tooltip(self) -> None:
        self.setToolTip(self._full if self.is_elided() else "")

    def paintEvent(self, e):
        # Elide while painting, at the real width (eliding before the layout settles is wrong on the first frame).
        p = QPainter(self)
        self.style().drawItemText(p, self.contentsRect(), int(self.alignment() | Qt.AlignmentFlag.AlignVCenter),
                                  self.palette(), self.isEnabled(), self._short(), self.foregroundRole())
        p.end()

    def is_elided(self) -> bool:
        return self._short() != self._full


class LevelBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.db: float | None = None
        self.dim = False
        self.setFixedSize(QSize(88, 6))

    def set_level(self, db: float | None, dim: bool) -> None:
        if db != self.db or dim != self.dim:
            self.db, self.dim = db, dim
            self.update()

    def paintEvent(self, _):
        c = theme.colors(is_dark())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        h = self.height()
        p.setBrush(QColor(c["meter_bg"]))
        p.drawRoundedRect(QRectF(0, 0, self.width(), h), h / 2, h / 2)
        if self.db is not None:
            ratio = min(1.0, max(0.0, (self.db + 60.0) / 60.0))
            if ratio > 0:
                color = c["meter"] if self.db < -9 else (c["meter_warm"] if self.db < -2 else c["meter_red"])
                p.setBrush(QColor(c["dim"] if self.dim else color))
                p.drawRoundedRect(QRectF(0, 0, max(h, self.width() * ratio), h), h / 2, h / 2)
        p.end()


# --- common window -------------------------------------------------------------------------------------
class CloseButton(QPushButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("close")
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tr("common.close"))
        self.setAccessibleName(tr("common.close"))

    def paintEvent(self, e):
        super().paintEvent(e)   # QSS: round background (on hover)
        c = theme.colors(is_dark())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = c["text"] if self.isEnabled() else c["line"]   # dimmed when disabled (e.g. during a conversion)
        p.setPen(QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        m = QPointF(self.width() / 2, self.height() / 2)
        d = 4.5
        p.drawLine(m + QPointF(-d, -d), m + QPointF(d, d))
        p.drawLine(m + QPointF(-d, d), m + QPointF(d, -d))
        p.end()


class TitleBar(QWidget):
    """Title area: [marker] Title ………… [×]. The window is dragged from here."""

    def __init__(self, title: str, window: "Window"):
        super().__init__(window)
        self.window_ = window
        self.setFixedHeight(TITLE_H)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(MARGIN, 0, 8, 0)
        lay.setSpacing(8)
        self.marker = QLabel()
        self.marker.hide()
        lay.addWidget(self.marker)
        self.title = QLabel(title)
        self.title.setObjectName("title")
        lay.addWidget(self.title, 1)
        self.close_button = CloseButton()
        self.close_button.clicked.connect(window.close)
        lay.addWidget(self.close_button)

    def set_marker(self, pm: QPixmap | None) -> None:
        if pm is None:
            self.marker.hide()
        else:
            self.marker.setPixmap(pm)
            self.marker.show()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemMove()
            e.accept()
        else:
            super().mousePressEvent(e)


class Window(QWidget):
    """One-piece window: frameless, rounded corners; the title area has the same colour as the content."""
    closed = Signal()

    def __init__(self, title: str, width: int):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle(title)
        self.setWindowIcon(theme.app_icon())
        self.setFixedWidth(width)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)   # room for the border line
        outer.setSpacing(0)
        self.title_bar = TitleBar(title, self)
        outer.addWidget(self.title_bar)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(MARGIN - 1, 0, MARGIN - 1, MARGIN - 1)
        self.body.setSpacing(SPACING)
        outer.addLayout(self.body)

    def set_title(self, text: str) -> None:
        self.title_bar.title.setText(text)
        self.setWindowTitle(text)

    def button_row(self, right: list[QPushButton], left: list[QPushButton] | None = None) -> QHBoxLayout:
        lay = QHBoxLayout()
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(8)
        for b in left or []:
            lay.addWidget(b)
        lay.addStretch(1)
        for b in right:
            lay.addWidget(b)
        self.body.addLayout(lay)
        return lay

    def paintEvent(self, _):
        c = theme.colors(is_dark())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(area, CORNER, CORNER)
        p.fillPath(path, QColor(c["window"]))
        p.setPen(QPen(QColor(c["border"]), 1))
        p.drawPath(path)
        p.end()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e):
        super().closeEvent(e)
        if e.isAccepted():
            self.closed.emit()


def button(text: str, name: str = "") -> QPushButton:
    b = QPushButton(text)
    if name:
        b.setObjectName(name)
    b.setMinimumWidth(84)
    b.setFixedHeight(32)
    return b


def line() -> QFrame:
    f = QFrame()
    f.setObjectName("line")
    return f


def sub_label(text: str, wrap: bool = True) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("sub")
    lbl.setWordWrap(wrap)
    return lbl


# --- icons ---------------------------------------------------------------------------------------------
def letter_icon(name: str, size: int = 28) -> QPixmap:
    """When no application icon is found: a rounded square with the initial (colour derived from the name)."""
    palette = ["#3584e4", "#2ec27e", "#e66100", "#9141ac", "#c64600", "#1c71d8", "#26a269", "#a51d2d"]
    color = palette[sum(map(ord, name or "?")) % len(palette)]
    ratio = 2
    pm = QPixmap(size * ratio, size * ratio)
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.28, size * 0.28)
    f = QFont()
    f.setPixelSize(int(size * 0.5))
    f.setWeight(QFont.Weight.DemiBold)
    p.setFont(f)
    p.setPen(QColor("#ffffff"))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, (name.strip() or "?")[0].upper())
    p.end()
    return pm


def speaker_icon(size: int = 28) -> QPixmap:
    ratio = 2
    pm = QPixmap(size * ratio, size * ratio)
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    c = theme.colors(is_dark())
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(c["accent"]))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.28, size * 0.28)
    s = size / 28
    p.setBrush(QColor("#ffffff"))
    body = QPainterPath()
    body.moveTo(7 * s, 11 * s)
    body.lineTo(11 * s, 11 * s)
    body.lineTo(15 * s, 7 * s)
    body.lineTo(15 * s, 21 * s)
    body.lineTo(11 * s, 17 * s)
    body.lineTo(7 * s, 17 * s)
    body.closeSubpath()
    p.drawPath(body)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#ffffff"), 1.8 * s, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawArc(QRectF(13 * s, 9.5 * s, 7 * s, 9 * s), -55 * 16, 110 * 16)
    p.drawArc(QRectF(13 * s, 6.5 * s, 11 * s, 15 * s), -55 * 16, 110 * 16)
    p.end()
    return pm


# --- source panel --------------------------------------------------------------------------------------
class SourceRow(QFrame):
    chosen = Signal(str)

    def __init__(self, key: str, parent=None):
        super().__init__(parent)
        self.key = key
        self.setObjectName("row")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.dim = False
        self._icon_key = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 12, 7)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(28, 28)
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(1)
        self.app = ElidedLabel()
        self.app.setObjectName("strong")
        self.title = ElidedLabel()
        self.title.setObjectName("sub")
        text.addWidget(self.app)
        text.addWidget(self.title)
        lay.addLayout(text, 1)
        self.bar = LevelBar()
        lay.addWidget(self.bar, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_content(self, app: str, title: str, icon: QIcon | None = None, icon_key=None) -> None:
        self.app.set_full_text(app)
        self.title.set_full_text(title or tr("common.unknown_title"))
        self.setAccessibleName(f"{app} {title}")
        if icon_key != self._icon_key or self.icon.pixmap().isNull():
            self._icon_key = icon_key
            if self.key == "system":
                self.icon.setPixmap(speaker_icon())
            elif icon is not None and not icon.isNull():
                self.icon.setPixmap(icon.pixmap(QSize(28, 28), self.devicePixelRatioF()))
            else:
                self.icon.setPixmap(letter_icon(app))

    def set_dim(self, dim: bool) -> None:
        if dim == self.dim:
            return
        self.dim = dim
        set_tone(self.app, "dim" if dim else "")
        self.icon.setEnabled(not dim)   # Qt draws a disabled icon dimmed

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.chosen.emit(self.key)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.chosen.emit(self.key)
        else:
            super().keyPressEvent(e)

    def _focus(self, on: bool) -> None:
        self.setProperty("focus", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def focusInEvent(self, e):
        # focus frame only when reached with the keyboard (so the first row does not look selected on opening)
        if e.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                          Qt.FocusReason.ShortcutFocusReason):
            self._focus(True)
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self._focus(False)
        super().focusOutEvent(e)


class WaveButton(QPushButton):
    """Small flat button with a drawn waveform glyph (opens the waveform viewer)."""

    def __init__(self, tooltip: str, parent=None):
        super().__init__(parent)
        self.setObjectName("rowicon")
        self.setFixedSize(30, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)

    def paintEvent(self, e):
        super().paintEvent(e)
        c = theme.colors(is_dark())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(c["accent"] if self.underMouse() else c["dim"]), 1.8, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap))
        m = self.height() / 2
        x0 = self.width() / 2 - 8
        for i, h in enumerate((2, 5, 8, 4, 7, 3)):
            x = x0 + i * 3.2
            p.drawLine(QPointF(x, m - h / 1.25), QPointF(x, m + h / 1.25))
        p.end()


class RecentRow(QFrame):
    """A row in the Recent recordings section: ▶ name ………… length [wave]. Click to play; the small button at
    the right opens the waveform viewer."""
    chosen = Signal(str)
    view_requested = Signal(str)

    def __init__(self, path: Path, seconds: float | None, parent=None):
        super().__init__(parent)
        self.path = path
        self.setObjectName("row")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(tr("panel.recent_play", name=path.name))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 5, 4, 5)
        lay.setSpacing(10)
        self.play = QLabel("▶")
        self.play.setObjectName("sub")
        self.play.setFixedWidth(28)
        self.play.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.play)
        self.name = ElidedLabel(path.name, middle=True)   # keep the extension visible (WAV / MP3 / FLAC)
        lay.addWidget(self.name, 1)
        self.length = QLabel(clock_text(seconds) if seconds is not None else "")
        self.length.setObjectName("sub")
        lay.addWidget(self.length)
        self.view_button = WaveButton(tr("panel.recent_view", name=path.name))
        self.view_button.clicked.connect(lambda: self.view_requested.emit(str(self.path)))
        lay.addWidget(self.view_button)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.chosen.emit(str(self.path))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.chosen.emit(str(self.path))
        else:
            super().keyPressEvent(e)


class SourcePanel(Window):
    source_chosen = Signal(str)
    recent_chosen = Signal(str)
    recent_view = Signal(str)
    WIDTH = 420
    ROW_H = 50

    def __init__(self, folder: Path):
        super().__init__(tr("panel.title"), self.WIDTH)
        self.setWindowTitle(tr("app.name"))
        self.body.setSpacing(6)
        self.body.addWidget(sub_label(tr("panel.hint")))
        self.system_row = SourceRow("system")
        self.system_row.chosen.connect(self.source_chosen)
        self.body.addWidget(self.system_row)
        self.body.addWidget(line())
        self.container = QWidget()
        self.list_layout = QVBoxLayout(self.container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(2)
        self.list_layout.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.container)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body.addWidget(self.scroll, 1)
        self.empty = sub_label(tr("panel.empty"))
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(52)
        self.body.addWidget(self.empty)
        # recent recordings
        self.recent_section = QWidget()
        rs = QVBoxLayout(self.recent_section)
        rs.setContentsMargins(0, 0, 0, 0)
        rs.setSpacing(2)
        rs.addWidget(line())
        self.recent_title = QLabel(tr("panel.recent"))
        self.recent_title.setObjectName("section")
        rs.addSpacing(4)
        rs.addWidget(self.recent_title)
        self.recent_list = QVBoxLayout()
        self.recent_list.setSpacing(0)
        rs.addLayout(self.recent_list)
        self.body.addWidget(self.recent_section)
        self.recent_section.hide()
        self.recent_rows: list[RecentRow] = []
        self._recent_signature = None
        self.body.addWidget(line())
        self.folder_label = ElidedLabel(tr("panel.folder", path=self._short_path(folder)), middle=True)
        self.folder_label.setObjectName("sub")
        self.body.addWidget(self.folder_label)
        self.rows: dict[str, SourceRow] = {}
        self.order: list[str] = []
        self._fit_height()

    @staticmethod
    def _short_path(p: Path) -> str:
        try:
            return "~/" + str(p.resolve().relative_to(Path.home()))
        except ValueError:
            return str(p)

    mouse_override: bool | None = None   # tests: simulate the mouse

    def mouse_over_list(self) -> bool:
        """While the mouse is over the list the rows do not move (so a click does not hit the wrong row)."""
        if self.mouse_override is not None:
            return bool(self.mouse_override)
        return self.scroll.isVisible() and self.scroll.underMouse()

    def update_rows(self, system, rows: list, audible: set[str], icons: dict | None = None) -> None:
        icons = icons or {}
        self.system_row.set_content(system.app, system.title)
        wanted = {r.key: r for r in rows}
        for k in list(self.rows):
            if k not in wanted:
                w = self.rows.pop(k)
                self.list_layout.removeWidget(w)
                w.deleteLater()
        for r in rows:
            w = self.rows.get(r.key)
            if w is None:
                w = SourceRow(r.key)
                w.chosen.connect(self.source_chosen)
                self.rows[r.key] = w
                self.list_layout.insertWidget(self.list_layout.count() - 1, w)
            icon, icon_key = icons.get(r.key, (None, None))
            w.set_content(r.app, r.title, icon, icon_key)
        # order: audible rows first, silent ones below; within a group the incoming order is kept. Not re-ordered
        # while the mouse is over the list.
        base = [r.key for r in rows]
        new = [k for k in base if k in audible] + [k for k in base if k not in audible]
        if self.mouse_over_list():
            new = [k for k in self.order if k in self.rows] + [k for k in new if k not in self.order]
        if new != self.order or len(new) != self.list_layout.count() - 1:
            for i, k in enumerate(new):
                w = self.rows[k]
                if self.list_layout.indexOf(w) != i:
                    self.list_layout.removeWidget(w)
                    self.list_layout.insertWidget(i, w)
            self.order = new
        self.empty.setVisible(not rows)
        self.scroll.setVisible(bool(rows))
        self._fit_height()

    def set_recent(self, recordings: list[tuple[Path, float | None]]) -> None:
        signature = [(str(p), s) for p, s in recordings]
        if signature == self._recent_signature:
            return
        self._recent_signature = signature
        for w in self.recent_rows:
            self.recent_list.removeWidget(w)
            w.deleteLater()
        self.recent_rows = []
        for path, seconds in recordings:
            w = RecentRow(path, seconds)
            w.chosen.connect(self.recent_chosen)
            w.view_requested.connect(self.recent_view)
            self.recent_list.addWidget(w)
            self.recent_rows.append(w)
        self.recent_section.setVisible(bool(recordings))
        self._fit_height()

    def _fit_height(self) -> None:
        # at most 5 rows are visible; the height comes from the rows' real size (depends on the font)
        visible = [self.rows[k] for k in self.order if k in self.rows][:5]
        if len(visible) < min(5, len(self.rows)):
            visible = list(self.rows.values())[:5]
        h = sum(max(self.ROW_H, w.sizeHint().height()) for w in visible)
        h += self.list_layout.spacing() * max(0, len(visible) - 1)
        self.scroll.setFixedHeight(h)
        self.adjustSize()


# --- recording window ----------------------------------------------------------------------------------
class RecordingWindow(Window):
    """While recording: elapsed time, source, state, Stop. Always kept open if there is no tray icon."""
    stop_requested = Signal()

    def __init__(self, has_tray: bool):
        super().__init__(tr("rec.title"), 340)
        self.has_tray = has_tray
        self.title_bar.set_marker(theme.dot(theme.RECORD_RED, 12))
        top = QHBoxLayout()
        top.setSpacing(12)
        self.time_label = QLabel("00:00")
        self.time_label.setObjectName("time")
        f = self.time_label.font()
        f.setFeature(QFont.Tag("tnum"), 1)
        self.time_label.setFont(f)
        top.addWidget(self.time_label)
        top.addStretch(1)
        self.stop_button = button(tr("rec.stop"), "stop")
        self.stop_button.clicked.connect(self.stop_requested)
        top.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(top)
        self.source_label = ElidedLabel()
        self.source_label.setObjectName("sub")
        self.body.addWidget(self.source_label)
        self.state_label = QLabel("")
        self.state_label.setWordWrap(True)
        self.body.addWidget(self.state_label)
        self.state_label.hide()

    def set_state(self, elapsed: float, source: str, state: str | None, warning: bool = False) -> None:
        self.time_label.setText(clock_text(elapsed))
        self.source_label.set_full_text(source)
        if state:
            set_tone(self.state_label, "warning" if warning else "dim")
            self.state_label.setText(state)
            self.state_label.show()
        else:
            self.state_label.hide()
        self.adjustSize()

    def finishing(self) -> None:
        self.stop_button.setEnabled(False)
        self.stop_button.setText(tr("rec.finishing"))

    def closeEvent(self, e):
        if not self.has_tray:  # Stop cannot be reached any other way: do not hide, minimize instead
            e.ignore()
            self.showMinimized()
        else:
            super().closeEvent(e)


# --- question ------------------------------------------------------------------------------------------
class QuestionWindow(Window):
    answered = Signal(int, bool)

    def __init__(self, info: dict, icon: QIcon | None = None):
        super().__init__(tr("question.title"), 400)
        self.no = int(info["no"])
        self.serial = info.get("serial")
        reason = str(info.get("reason", ""))
        intro = tr("question.several") if reason.startswith("several") else tr("question.reopened")
        a = QLabel(intro + " " + tr("question.ask"))
        a.setWordWrap(True)
        self.body.addWidget(a)
        box = QFrame()
        box.setObjectName("box")
        k = QHBoxLayout(box)
        k.setContentsMargins(10, 8, 12, 8)
        k.setSpacing(10)
        app = str(info.get("app") or tr("common.unknown_app"))
        ic = QLabel()
        ic.setFixedSize(28, 28)
        ic.setPixmap(icon.pixmap(QSize(28, 28), self.devicePixelRatioF()) if icon and not icon.isNull()
                     else letter_icon(app))
        k.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
        m = QVBoxLayout()
        m.setSpacing(1)
        self.app = ElidedLabel(app)
        self.app.setObjectName("strong")
        title = str(info.get("title") or "")
        if not info.get("trusted", True) or not title:
            title = tr("common.unknown_title")
        self.title = ElidedLabel(title)
        self.title.setObjectName("sub")
        m.addWidget(self.app)
        m.addWidget(self.title)
        k.addLayout(m, 1)
        self.bar = LevelBar()
        k.addWidget(self.bar, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addWidget(box)
        self.body.addWidget(sub_label(tr("question.meanwhile")))
        self.no_button = button(tr("question.no"))
        self.yes_button = button(tr("question.yes"), "primary")
        self.yes_button.setDefault(True)
        self.no_button.clicked.connect(lambda: self.answered.emit(self.no, False))
        self.yes_button.clicked.connect(lambda: self.answered.emit(self.no, True))
        self.button_row([self.no_button, self.yes_button])

    def lock(self) -> None:
        self.yes_button.setEnabled(False)
        self.no_button.setEnabled(False)


# --- finish --------------------------------------------------------------------------------------------
class NameEdit(QLineEdit):
    """File name box. When not focused, a name that does not fit is shown from the start and ends with "…" (full
    name in the tooltip); while editing (focused) the whole text can be navigated with the cursor."""

    def __init__(self, text: str):
        super().__init__(text)
        self.textChanged.connect(lambda _: self._tooltip())

    def _text_area(self):
        opt = QStyleOptionFrame()
        self.initStyleOption(opt)
        r = self.style().subElementRect(QStyle.SubElement.SE_LineEditContents, opt, self)
        r = r.marginsRemoved(self.textMargins())
        return r.adjusted(2, 0, -2, 0)   # QLineEdit's own horizontal padding

    def is_elided(self) -> bool:
        return self.fontMetrics().horizontalAdvance(self.text()) > self._text_area().width()

    def _tooltip(self) -> None:
        self.setToolTip((self.text() + "\n\n" if self.is_elided() else "") + tr("finish.name_tooltip"))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._tooltip()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.setCursorPosition(0)   # show from the start when focus leaves
        self.deselect()

    def paintEvent(self, e):
        if self.hasFocus() or not self.is_elided():
            super().paintEvent(e)
            return
        r = self._text_area()
        group = QPalette.ColorGroup.Normal if self.isEnabled() else QPalette.ColorGroup.Disabled
        p = QPainter(self)
        p.setPen(self.palette().color(group, QPalette.ColorRole.Text))
        p.setFont(self.font())
        p.drawText(r, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                   self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, r.width()))
        p.end()


class FormatPicker(QWidget):
    """Segmented WAV / MP3 / FLAC picker."""
    chosen = Signal(str)
    FORMATS = ("wav", "mp3", "flac")

    def __init__(self, fmt: str):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for i, f in enumerate(self.FORMATS):
            b = QPushButton(f.upper())
            b.setObjectName("format")
            b.setProperty("side", "left" if i == 0 else "right" if i == len(self.FORMATS) - 1 else "middle")
            b.setCheckable(True)
            b.setFixedHeight(28)
            b.setMinimumWidth(52)
            b.setAccessibleName(tr("finish.format", format=f.upper()))
            b.clicked.connect(lambda _=False, f=f: self.chosen.emit(f))
            self.group.addButton(b)
            self.buttons[f] = b
            lay.addWidget(b)
        self.select(fmt)

    def select(self, fmt: str) -> None:
        if fmt in self.buttons:
            self.buttons[fmt].setChecked(True)

    def selected(self) -> str:
        return next((f for f, b in self.buttons.items() if b.isChecked()), "wav")


class FinishWindow(Window):
    """Saved: name (editable in place, the extension is kept), length and size, Delete / Open folder / Play."""
    play = Signal()
    open_folder = Signal()
    view = Signal()
    rename_requested = Signal(str)   # new name (without extension); the controller renames and calls rename_result
    delete = Signal()
    undo = Signal()
    format_chosen = Signal(str)      # wav / mp3 / flac; the controller converts and calls conversion_*
    TIMEOUT_MS = int(os.environ.get("LYRESBIRD_FINISH_MS", "60000"))   # tests can shorten it
    UNDO_MS = 10_000

    def __init__(self, result: dict, size: str, note: str | None = None, fmt: str = "wav"):
        super().__init__(tr("finish.title"), 400)
        self.title_bar.set_marker(theme.dot(theme.colors(is_dark())["meter"], 12))
        self.path = Path(result.get("path", ""))
        # name row: [name............][.wav]
        self.name_box = QFrame()
        self.name_box.setObjectName("namebox")
        nb = QHBoxLayout(self.name_box)
        nb.setContentsMargins(8, 0, 10, 0)
        nb.setSpacing(4)
        self.name_edit = NameEdit(self.path.stem)
        self.name_edit.setObjectName("name")
        self.name_edit.setMaxLength(150)
        self.name_edit.setFrame(False)
        self.name_edit.setAccessibleName(tr("finish.name"))
        self.name_edit.setCursorPosition(0)
        nb.addWidget(self.name_edit, 1)
        self.ext_label = QLabel(self.path.suffix)
        self.ext_label.setObjectName("sub")
        nb.addWidget(self.ext_label)
        self.name_box.setFixedHeight(34)
        self.body.addWidget(self.name_box)
        self.name_edit.installEventFilter(self)
        self._last_typed = 0.0
        self.name_edit.textEdited.connect(self._typed)
        self.name_edit.returnPressed.connect(self._name_done)
        self.name_edit.editingFinished.connect(self._name_done)
        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.hide()
        self.body.addWidget(self.message)
        # info row: Length … · size ………… [WAV|MP3|FLAC]
        self.seconds = float(result.get("seconds", 0))
        ir = QHBoxLayout()
        ir.setSpacing(8)
        self.info = sub_label("", wrap=False)
        ir.addWidget(self.info, 1)
        self.picker = FormatPicker(fmt)
        self.picker.setToolTip(tr("finish.format_tooltip"))
        self.picker.chosen.connect(self._format_clicked)
        ir.addWidget(self.picker)
        self.body.addLayout(ir)
        self.set_size(size)
        # conversion state
        self.convert_box = QWidget()
        cb = QVBoxLayout(self.convert_box)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(6)
        self.convert_text = sub_label("", wrap=False)
        cb.addWidget(self.convert_text)
        self.convert_bar = QProgressBar()
        self.convert_bar.setObjectName("progress")
        self.convert_bar.setRange(0, 1000)
        self.convert_bar.setTextVisible(False)
        self.convert_bar.setFixedHeight(4)
        cb.addWidget(self.convert_bar)
        self.body.addWidget(self.convert_box)
        self.convert_box.hide()
        self.converting = False
        notes = []
        for c in result.get("kept_candidates") or []:
            if c.get("file"):
                name = c.get("title") or c.get("app") or tr("common.new_source")
                notes.append(tr("finish.candidate_saved", name=name, file=Path(c["file"]).name))
        if not result.get("valid_wav", True):
            notes.append(tr("finish.not_verified", error=result.get("error")))
        if note:
            notes.append(note)
        self.notes = []
        for n in notes:
            lbl = QLabel(n)
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            set_tone(lbl, "warning")
            self.body.addWidget(lbl)
            self.notes.append(lbl)
        # deleted strip
        self.strip = QFrame()
        self.strip.setObjectName("box")
        sl = QHBoxLayout(self.strip)
        sl.setContentsMargins(12, 6, 6, 6)
        self.strip_text = QLabel(tr("finish.trashed"))
        sl.addWidget(self.strip_text, 1)
        self.undo_button = button(tr("finish.undo"))
        self.undo_button.clicked.connect(self.undo)
        sl.addWidget(self.undo_button)
        self.body.addWidget(self.strip)
        self.strip.hide()
        self.delete_button = button(tr("finish.delete"), "delete")
        self.folder_button = button(tr("finish.open_folder"))
        self.play_button = button(tr("finish.play"), "primary")
        self.play_button.setDefault(True)
        self.view_button = button(tr("finish.waveform"))
        self.view_button.setToolTip(tr("finish.waveform_tooltip"))
        self.delete_button.clicked.connect(self.delete)
        self.folder_button.clicked.connect(self.open_folder)
        self.play_button.clicked.connect(self.play)
        self.view_button.clicked.connect(self.view)
        self.button_row([self.folder_button, self.view_button, self.play_button], left=[self.delete_button])
        # four buttons: widen the window if their text needs it (depends on the font)
        buttons = (self.delete_button, self.folder_button, self.view_button, self.play_button)
        for b in buttons:
            b.ensurePolished()
        needed = sum(max(b.minimumWidth(), b.sizeHint().width()) for b in buttons) + 3 * 8 + 2 * MARGIN + 24
        self.setFixedWidth(max(400, needed))
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._timeout)
        self.timer.start(self.TIMEOUT_MS)
        self.undo_timer = QTimer(self)
        self.undo_timer.setSingleShot(True)
        self.undo_timer.timeout.connect(self.close)
        self.deleted = False
        self._last_requested = self.path.stem

    mouse_inside = False

    def _refit(self) -> None:
        """Shrink the window to its content after items are shown or hidden (the layout updates lazily)."""
        self.layout().invalidate()
        self.layout().activate()
        self.adjustSize()
        QTimer.singleShot(0, self.adjustSize)

    def set_size(self, size: str) -> None:
        self.info.setText(tr("finish.info", length=duration_text(self.seconds), size=size))

    # format / conversion
    def _format_clicked(self, fmt: str) -> None:
        if not self.deleted:
            self.timer.start(self.TIMEOUT_MS)
        if fmt != self.path.suffix.lstrip(".").lower():
            self.format_chosen.emit(fmt)

    def conversion_started(self, fmt: str) -> None:
        self.converting = True
        self.timer.stop()
        self.message.hide()
        self.picker.select(fmt)
        self.convert_text.setText(tr("finish.converting", format=fmt.upper()))
        self.convert_bar.setValue(0)
        self.convert_box.show()
        for w in (self.name_box, self.picker, self.delete_button):
            w.setEnabled(False)
        self.title_bar.close_button.setEnabled(False)
        self.title_bar.close_button.setToolTip(tr("finish.close_after_convert"))
        self._refit()

    def conversion_progress(self, ratio: float, stage: str | None = None) -> None:
        self.convert_bar.setValue(int(max(0.0, min(1.0, ratio)) * 1000))
        if stage == "verifying":
            self.convert_text.setText(tr("finish.verifying"))

    def conversion_done(self, path: Path | None, size: str | None, message: str = "", error: bool = False) -> None:
        self.converting = False
        self.convert_box.hide()
        for w in (self.name_box, self.picker, self.delete_button):
            w.setEnabled(True)
        self.title_bar.close_button.setEnabled(True)
        self.title_bar.close_button.setToolTip(tr("common.close"))
        if path is not None:
            self.path = path
            self.name_edit.setText(path.stem)
            self._last_requested = path.stem
            self.ext_label.setText(path.suffix)
        if size:
            self.set_size(size)
        self.picker.select(self.path.suffix.lstrip(".").lower())
        if message:
            self.message.setText(message)
            set_tone(self.message, "error" if error else "dim")
            self.message.show()
        else:
            self.message.hide()
        if not self.deleted:
            self.timer.start(self.TIMEOUT_MS)
        self._refit()

    def closeEvent(self, e):
        if self.converting:   # does not close during a conversion (×, Esc, automatic close)
            e.ignore()
            return
        super().closeEvent(e)

    def enterEvent(self, e):
        self.mouse_inside = True
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.mouse_inside = False
        super().leaveEvent(e)

    def eventFilter(self, obj, event):
        if obj is self.name_edit and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.name_box.setProperty("focus", event.type() == QEvent.Type.FocusIn)
            self.name_box.style().unpolish(self.name_box)
            self.name_box.style().polish(self.name_box)
        return super().eventFilter(obj, event)

    def showEvent(self, e):
        super().showEvent(e)
        self.play_button.setFocus()   # do not open with focus in the name box (Enter → Play)

    # rename
    def _typed(self, _text) -> None:
        self._last_typed = time.monotonic()
        if not self.deleted:
            self.timer.start(self.TIMEOUT_MS)

    def _name_done(self) -> None:
        new = self.name_edit.text()
        if new == self._last_requested:
            return
        self._last_requested = new
        self.rename_requested.emit(new)

    def rename_result(self, path: Path | None, message: str = "", error: bool = False) -> None:
        if not self.deleted:
            self.timer.start(self.TIMEOUT_MS)   # every interaction restarts the close timer
        if path is not None:
            self.path = path
            self.name_edit.setText(path.stem)
            self._last_requested = path.stem
        if message:
            self.message.setText(message)
            set_tone(self.message, "error" if error else "dim")
            self.message.show()
        else:
            self.message.hide()
        if error:
            self.name_edit.setFocus()
            self.name_edit.selectAll()
        elif path is not None and self.name_edit.hasFocus():
            self.play_button.setFocus()
        self.adjustSize()

    def editing(self) -> bool:
        """There is an unsaved name change, or the name box was typed into within the last 15 s."""
        return (self.name_edit.text() != self.path.stem
                or (self.name_edit.hasFocus() and time.monotonic() - self._last_typed < 15))

    # delete
    def show_deleted(self) -> None:
        self.deleted = True
        self.timer.stop()
        self.message.hide()
        self.name_box.setEnabled(False)
        for b in (self.delete_button, self.folder_button, self.play_button, self.picker):
            b.setEnabled(False)
        self.strip.show()
        self.undo_button.setFocus()
        self.undo_timer.start(self.UNDO_MS)
        self.adjustSize()

    def show_restored(self) -> None:
        self.deleted = False
        self.undo_timer.stop()
        self.strip.hide()
        self.name_box.setEnabled(True)
        for b in (self.delete_button, self.folder_button, self.play_button, self.picker):
            b.setEnabled(True)
        self.timer.start(self.TIMEOUT_MS)
        self.adjustSize()

    def _timeout(self) -> None:
        # does not close by itself while the mouse is over it or the name is being edited
        if self.mouse_inside or self.editing() or self.deleted or self.converting:
            self.timer.start(10_000)
        else:
            self.close()


# --- error ---------------------------------------------------------------------------------------------
class ErrorWindow(Window):
    def __init__(self, message: str, details: str = ""):
        super().__init__(tr("error.title"), 400)
        self.title_bar.set_marker(theme.dot(theme.colors(is_dark())["meter_red"], 12))
        self.message = QLabel(message)
        self.message.setWordWrap(True)
        self.body.addWidget(self.message)
        if details:
            d = sub_label(tr("error.details", details=details[-300:]))
            d.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.body.addWidget(d)
        self.ok_button = button(tr("common.ok"), "primary")
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self.close)
        self.button_row([self.ok_button])
