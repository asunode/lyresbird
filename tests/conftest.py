"""Shared test settings: Qt runs offscreen (no window ever appears on the desktop) and the UI language is English."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LYRESBIRD_LANG"] = "en"
