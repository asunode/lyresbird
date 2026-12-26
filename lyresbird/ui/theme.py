"""Light / dark theme (Fusion + palette) and drawn icons.

The theme follows the system colour scheme (QStyleHints.colorScheme; on GNOME through the portal). It can be forced
with LYRESBIRD_THEME=light|dark (tests and screenshots).
"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QApplication

RECORD_RED = "#e01b24"
APP_ICON = Path(__file__).resolve().parent.parent / "data" / "lyresbird.svg"

COLORS = {
    "light": {"window": "#f6f5f4", "base": "#ffffff", "text": "#1e1e1e", "dim": "#77767b",
              "button": "#ebebeb", "accent": "#3584e4", "accent_text": "#ffffff", "line": "#d6d6d6",
              "row_hover": "#e8f0fb", "meter_bg": "#e3e3e3", "meter": "#2ec27e", "meter_warm": "#e5a50a",
              "meter_red": "#e01b24", "warning": "#8a5800",
              "border": "#c8c7c6", "error": "#c01c28", "close_hover": "#e4e3e2", "input": "#ffffff"},
    "dark": {"window": "#242424", "base": "#1e1e1e", "text": "#f0f0f0", "dim": "#9a9996",
             "button": "#3a3a3a", "accent": "#62a0ea", "accent_text": "#101010", "line": "#3d3d3d",
             "row_hover": "#2f3a48", "meter_bg": "#3a3a3a", "meter": "#33d17a", "meter_warm": "#f6d32d",
             "meter_red": "#ff5a5f", "warning": "#f6d32d",
             "border": "#454545", "error": "#ff7b7b", "close_hover": "#3a3a3a", "input": "#1b1b1b"},
}


def system_is_dark() -> bool:
    forced = os.environ.get("LYRESBIRD_THEME")
    if forced in ("light", "dark"):
        return forced == "dark"
    return QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def colors(dark: bool) -> dict[str, str]:
    return COLORS["dark" if dark else "light"]


def apply(app: QApplication, dark: bool) -> None:
    c = colors(dark)
    app.setStyle("Fusion")   # Qt creates and owns the style (a Python-owned QStyle could be freed while in use)
    p = QPalette()
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        p.setColor(group, QPalette.ColorRole.Window, QColor(c["window"]))
        p.setColor(group, QPalette.ColorRole.WindowText, QColor(c["text"]))
        p.setColor(group, QPalette.ColorRole.Base, QColor(c["base"]))
        p.setColor(group, QPalette.ColorRole.AlternateBase, QColor(c["window"]))
        p.setColor(group, QPalette.ColorRole.Text, QColor(c["text"]))
        p.setColor(group, QPalette.ColorRole.Button, QColor(c["button"]))
        p.setColor(group, QPalette.ColorRole.ButtonText, QColor(c["text"]))
        p.setColor(group, QPalette.ColorRole.Highlight, QColor(c["accent"]))
        p.setColor(group, QPalette.ColorRole.HighlightedText, QColor(c["accent_text"]))
        p.setColor(group, QPalette.ColorRole.PlaceholderText, QColor(c["dim"]))
        p.setColor(group, QPalette.ColorRole.ToolTipBase, QColor(c["base"]))
        p.setColor(group, QPalette.ColorRole.ToolTipText, QColor(c["text"]))
        p.setColor(group, QPalette.ColorRole.Mid, QColor(c["line"]))
        p.setColor(group, QPalette.ColorRole.Link, QColor(c["accent"]))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(c["dim"]))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor(c["dim"]))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(c["dim"]))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, QColor(c["button"]))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Window, QColor(c["window"]))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, QColor(c["base"]))
    app.setPalette(p)
    app.setProperty("lyresbird_dark", dark)
    app.setStyleSheet(stylesheet(dark))


def stylesheet(dark: bool) -> str:
    """Shared style: title 11.5 pt semi-bold; body in the system font size; buttons 32 px with 8 px corners."""
    c = colors(dark)
    return f"""
    QLabel#title {{ font-size: 11.5pt; font-weight: 600; }}
    QLabel#strong {{ font-weight: 600; }}
    QLabel#section {{ color: {c['dim']}; font-size: 9pt; font-weight: 600; }}
    QLabel#time {{ font-size: 20pt; font-weight: 600; }}
    QLabel#sub, QLabel#dim {{ color: {c['dim']}; }}
    QFrame#row {{ border-radius: 8px; background: transparent; }}
    QFrame#row:hover, QFrame#row[focus="true"] {{ background: {c['row_hover']}; }}
    QLabel[tone="dim"] {{ color: {c['dim']}; }}
    QLabel[tone="warning"] {{ color: {c['warning']}; }}
    QLabel[tone="error"] {{ color: {c['error']}; }}
    QFrame#box {{ border-radius: 8px; background: {c['row_hover']}; }}
    QFrame#namebox {{ border-radius: 8px; background: {c['input']}; border: 1px solid {c['line']}; }}
    QFrame#namebox[focus="true"] {{ border-color: {c['accent']}; }}
    QLineEdit#name {{ background: transparent; border: none; padding: 0; color: {c['text']};
                      selection-background-color: {c['accent']}; selection-color: {c['accent_text']}; }}
    QFrame#line {{ background: {c['line']}; max-height: 1px; min-height: 1px; border: none; }}
    QPushButton {{ padding: 0 16px; border-radius: 8px; border: 1px solid {c['line']};
                   background: {c['button']}; color: {c['text']}; }}
    QPushButton:hover {{ border-color: {c['accent']}; }}
    QPushButton:focus {{ border-color: {c['accent']}; }}
    QPushButton:disabled {{ color: {c['dim']}; border-color: {c['line']}; }}
    QPushButton#primary {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']};
                           font-weight: 600; }}
    QPushButton#primary:disabled {{ background: {c['button']}; color: {c['dim']}; border-color: {c['line']}; }}
    QPushButton#delete {{ color: {c['error']}; }}
    QPushButton#delete:disabled {{ color: {c['dim']}; }}
    QPushButton#stop {{ background: {RECORD_RED}; color: #ffffff; border-color: {RECORD_RED};
                        font-weight: 600; }}
    QPushButton#stop:disabled {{ background: {c['button']}; color: {c['dim']}; border-color: {c['line']}; }}
    QPushButton#close {{ border: none; border-radius: 14px; background: transparent; padding: 0; min-width: 0; }}
    QPushButton#close:hover {{ background: {c['close_hover']}; }}
    QPushButton#format {{ padding: 0 10px; border-radius: 0; font-size: 9pt; font-weight: 600; }}
    QPushButton#format[side="left"] {{ border-top-left-radius: 7px; border-bottom-left-radius: 7px; }}
    QPushButton#format[side="right"] {{ border-top-right-radius: 7px; border-bottom-right-radius: 7px; }}
    QPushButton#format[side="middle"] {{ border-left: none; border-right: none; }}
    QPushButton#format:checked {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; }}
    QPushButton#format:checked:disabled {{ background: {c['line']}; color: {c['dim']}; border-color: {c['line']}; }}
    QProgressBar#progress {{ border: none; border-radius: 2px; background: {c['meter_bg']}; }}
    QProgressBar#progress::chunk {{ border-radius: 2px; background: {c['accent']}; }}
    QPushButton#link {{ border: none; background: transparent; padding: 0 6px; min-width: 0; min-height: 0;
                        color: {c['dim']}; font-size: 9pt; }}
    QPushButton#link:hover {{ color: {c['accent']}; }}
    QPushButton#link:disabled {{ color: {c['line']}; }}
    QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
    QScrollBar#viewer:horizontal {{ background: transparent; height: 10px; margin: 0; border: none; }}
    QScrollBar#viewer::handle:horizontal {{ background: {c['line']}; border-radius: 4px; min-width: 24px;
                                            margin: 2px 0; }}
    QScrollBar#viewer::handle:horizontal:hover {{ background: {c['dim']}; }}
    QScrollBar#viewer::add-line, QScrollBar#viewer::sub-line {{ width: 0; border: none; background: none; }}
    QScrollBar#viewer::add-page, QScrollBar#viewer::sub-page {{ background: none; }}
    QToolTip {{ color: {c['text']}; background: {c['base']}; border: 1px solid {c['line']}; padding: 4px; }}
    """


def recording_icon(size: int = 64, lit: bool = True) -> QIcon:
    """Tray icon: a red dot (recording in progress)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ffffff"))
    p.drawEllipse(QRectF(size * 0.12, size * 0.12, size * 0.76, size * 0.76))
    p.setBrush(QColor(RECORD_RED if lit else "#9a9996"))
    p.drawEllipse(QRectF(size * 0.2, size * 0.2, size * 0.6, size * 0.6))
    p.end()
    return QIcon(pm)


_app_icon: QIcon | None = None


def app_icon() -> QIcon:
    """The application icon (lyresbird.svg), rendered once."""
    global _app_icon
    if _app_icon is None:
        from PySide6.QtCore import QByteArray
        from PySide6.QtSvg import QSvgRenderer
        renderer = QSvgRenderer(QByteArray(APP_ICON.read_bytes()))
        icon = QIcon()
        for size in (16, 24, 32, 48, 64, 128, 256):
            pm = QPixmap(size, size)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.render(p)
            p.end()
            icon.addPixmap(pm)
        _app_icon = icon
    return _app_icon


def dot(color: str, size: int = 12) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QRectF(1, 1, size - 2, size - 2))
    p.end()
    return pm
