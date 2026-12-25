#!/usr/bin/python3
"""Top bar icon helper: a StatusNotifierItem with an elapsed-time label, plus dbusmenu.

Qt's QSystemTrayIcon cannot put text (a label) next to the icon. Ubuntu's AppIndicator extension shows the
`XAyatanaLabel` property of a StatusNotifierItem next to the icon. This helper publishes an item carrying that
property over Gio (GDBus). It runs with the system Python (/usr/bin/python3) and python3-gi as a separate process,
a child of the UI.

Protocol (one JSON object per line):
  stdin  ← {"label": "00:12", "tooltip": "...", "menu": [{"id": 1, "text": "Stop", "enabled": true},
                                                          {"separator": true}, ...]}
           {"quit": true}   (also quits when stdin closes)
  stdout → {"ready": true, "name": ":1.N"}  |  {"clicked": ID}  |  {"activate": true}  |  {"error": "..."}
           {"read": "XAyatanaLabel", "by": ":1.M"}  (once, when the extension first reads the label; for tests)
"""
import json
import math
import os
import sys

import warnings

import gi

warnings.filterwarnings("ignore", category=DeprecationWarning)
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

SNI_XML = """
<node>
 <interface name="org.kde.StatusNotifierItem">
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="WindowId" type="i" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="IconPixmap" type="a(iiay)" access="read"/>
  <property name="OverlayIconName" type="s" access="read"/>
  <property name="AttentionIconName" type="s" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
  <property name="XAyatanaLabel" type="s" access="read"/>
  <property name="XAyatanaLabelGuide" type="s" access="read"/>
  <property name="XAyatanaOrderingIndex" type="u" access="read"/>
  <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
  <signal name="NewTitle"/>
  <signal name="NewIcon"/>
  <signal name="NewToolTip"/>
  <signal name="NewStatus"><arg name="status" type="s"/></signal>
  <signal name="XAyatanaNewLabel"><arg name="label" type="s"/><arg name="guide" type="s"/></signal>
 </interface>
</node>"""

MENU_XML = """
<node>
 <interface name="com.canonical.dbusmenu">
  <property name="Version" type="u" access="read"/>
  <property name="TextDirection" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="IconThemePath" type="as" access="read"/>
  <method name="GetLayout">
   <arg type="i" name="parentId" direction="in"/><arg type="i" name="recursionDepth" direction="in"/>
   <arg type="as" name="propertyNames" direction="in"/>
   <arg type="u" name="revision" direction="out"/><arg type="(ia{sv}av)" name="layout" direction="out"/>
  </method>
  <method name="GetGroupProperties">
   <arg type="ai" name="ids" direction="in"/><arg type="as" name="propertyNames" direction="in"/>
   <arg type="a(ia{sv})" name="properties" direction="out"/>
  </method>
  <method name="GetProperty">
   <arg type="i" name="id" direction="in"/><arg type="s" name="name" direction="in"/>
   <arg type="v" name="value" direction="out"/>
  </method>
  <method name="Event">
   <arg type="i" name="id" direction="in"/><arg type="s" name="eventId" direction="in"/>
   <arg type="v" name="data" direction="in"/><arg type="u" name="timestamp" direction="in"/>
  </method>
  <method name="EventGroup">
   <arg type="a(isvu)" name="events" direction="in"/><arg type="ai" name="idErrors" direction="out"/>
  </method>
  <method name="AboutToShow">
   <arg type="i" name="id" direction="in"/><arg type="b" name="needUpdate" direction="out"/>
  </method>
  <method name="AboutToShowGroup">
   <arg type="ai" name="ids" direction="in"/><arg type="ai" name="updatesNeeded" direction="out"/>
   <arg type="ai" name="idErrors" direction="out"/>
  </method>
  <signal name="ItemsPropertiesUpdated">
   <arg type="a(ia{sv})" name="updatedProps"/><arg type="a(ias)" name="removedProps"/>
  </signal>
  <signal name="LayoutUpdated"><arg type="u" name="revision"/><arg type="i" name="parent"/></signal>
  <signal name="ItemActivationRequested"><arg type="i" name="id"/><arg type="u" name="timestamp"/></signal>
 </interface>
</node>"""

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
RED = (0xE0, 0x1B, 0x24)


def emit(j: dict) -> None:
    try:
        sys.stdout.write(json.dumps(j, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except (BrokenPipeError, ValueError):
        os._exit(0)


def dot_pixels(size: int) -> bytes:
    """Filled red circle with a thin white ring; ARGB32, network byte order (SNI IconPixmap)."""
    out = bytearray()
    m = (size - 1) / 2.0
    r_out, r_in = size * 0.40, size * 0.32
    for y in range(size):
        for x in range(size):
            d = math.hypot(x - m, y - m)
            a_out = max(0.0, min(1.0, r_out + 0.5 - d))
            a_in = max(0.0, min(1.0, r_in + 0.5 - d))
            if a_out <= 0:
                out += b"\x00\x00\x00\x00"
                continue
            # outer ring white, inside red
            rr = int(255 * (1 - a_in) + RED[0] * a_in)
            gg = int(255 * (1 - a_in) + RED[1] * a_in)
            bb = int(255 * (1 - a_in) + RED[2] * a_in)
            out += bytes((int(255 * a_out), rr, gg, bb))
    return bytes(out)


class Helper:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.label = ""
        self.tooltip = os.environ.get("LYRESBIRD_TRAY_TOOLTIP", "Recording audio")
        self.title = os.environ.get("LYRESBIRD_TRAY_TITLE", "Lyresbird")
        self.menu: list[dict] = []
        self.revision = 1
        self.label_read = False
        self.pixmaps = [(n, n, dot_pixels(n)) for n in (16, 22, 32, 48)]
        sni = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        menu = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        self.bus.register_object(SNI_PATH, sni, self._sni_call, self._sni_property, None)
        self.bus.register_object(MENU_PATH, menu, self._menu_call, self._menu_property, None)
        self.name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        Gio.bus_own_name_on_connection(self.bus, self.name, Gio.BusNameOwnerFlags.NONE, self._name_acquired,
                                       self._name_lost)

    # --- registration ---------------------------------------------------------------------------------------
    def _name_acquired(self, _bus, _name):
        try:
            host = self.bus.call_sync("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                                      "org.freedesktop.DBus.Properties", "Get",
                                      GLib.Variant("(ss)", ("org.kde.StatusNotifierWatcher",
                                                            "IsStatusNotifierHostRegistered")),
                                      None, Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
            if not host:
                emit({"error": "no host shows status icons in the top bar"})
                loop.quit()
                return
            self.bus.call_sync("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                               "org.kde.StatusNotifierWatcher", "RegisterStatusNotifierItem",
                               GLib.Variant("(s)", (self.name,)), None, Gio.DBusCallFlags.NONE, 3000, None)
            emit({"ready": True, "name": self.bus.get_unique_name()})
        except GLib.Error as e:
            emit({"error": f"no StatusNotifierWatcher: {e.message}"})
            loop.quit()

    def _name_lost(self, _bus, _name):
        emit({"error": "could not acquire the D-Bus name"})
        loop.quit()

    def _signal(self, path, interface, name, value=None):
        try:
            self.bus.emit_signal(None, path, interface, name, value)
        except GLib.Error:
            pass

    # --- StatusNotifierItem --------------------------------------------------------------------------
    def _sni_property(self, _bus, sender, _path, _interface, name):
        if os.environ.get("LYRESBIRD_TRAY_DEBUG"):
            print("property", name, sender, file=sys.stderr, flush=True)
        if name == "XAyatanaLabel" and not self.label_read:
            self.label_read = True
            emit({"read": name, "by": sender})
        d = {
            "Category": GLib.Variant("s", "ApplicationStatus"), "Id": GLib.Variant("s", "lyresbird"),
            "Title": GLib.Variant("s", self.title), "Status": GLib.Variant("s", "Active"),
            "WindowId": GLib.Variant("i", 0), "IconName": GLib.Variant("s", ""),
            "IconPixmap": GLib.Variant("a(iiay)", self.pixmaps),
            "OverlayIconName": GLib.Variant("s", ""), "AttentionIconName": GLib.Variant("s", ""),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", ("", [], self.title, self.tooltip)),
            "ItemIsMenu": GLib.Variant("b", True), "Menu": GLib.Variant("o", MENU_PATH),
            "XAyatanaLabel": GLib.Variant("s", self.label),
            "XAyatanaLabelGuide": GLib.Variant("s", "0:00:00" if len(self.label) > 5 else "00:00"),
            "XAyatanaOrderingIndex": GLib.Variant("u", 0),
        }
        return d.get(name)

    def _sni_call(self, _bus, _sender, _path, _interface, method, _params, call):
        if method in ("Activate", "SecondaryActivate"):
            emit({"activate": True})
        call.return_value(None)

    # --- dbusmenu ------------------------------------------------------------------------------------
    def _item_properties(self, item: dict) -> dict:
        if item.get("separator"):
            return {"type": GLib.Variant("s", "separator"), "visible": GLib.Variant("b", True)}
        return {"label": GLib.Variant("s", item.get("text", "")),
                "enabled": GLib.Variant("b", bool(item.get("enabled", True))),
                "visible": GLib.Variant("b", True)}

    def _layout(self):
        children = []
        for i, item in enumerate(self.menu):
            oid = int(item.get("id", 1000 + i))
            children.append(GLib.Variant("(ia{sv}av)", (oid, self._item_properties(item), [])))
        root = (0, {"children-display": GLib.Variant("s", "submenu")}, children)
        return root

    def _menu_property(self, _bus, _sender, _path, _interface, name):
        return {"Version": GLib.Variant("u", 3), "TextDirection": GLib.Variant("s", "ltr"),
                "Status": GLib.Variant("s", "normal"), "IconThemePath": GLib.Variant("as", [])}.get(name)

    def _item(self, oid: int):
        for i, item in enumerate(self.menu):
            if int(item.get("id", 1000 + i)) == oid:
                return item
        return None

    def _menu_call(self, _bus, _sender, _path, _interface, method, params, call):
        p = params.unpack()
        if method == "GetLayout":
            call.return_value(GLib.Variant("(u(ia{sv}av))", (self.revision, self._layout())))
        elif method == "GetGroupProperties":
            result = []
            for oid in p[0]:
                item = self._item(oid)
                if item is not None:
                    result.append((oid, self._item_properties(item)))
            call.return_value(GLib.Variant("(a(ia{sv}))", (result,)))
        elif method == "GetProperty":
            item = self._item(p[0])
            v = self._item_properties(item).get(p[1]) if item else None
            call.return_value(GLib.Variant("(v)", (v or GLib.Variant("s", ""),)))
        elif method == "Event":
            if p[1] == "clicked":
                emit({"clicked": p[0]})
            call.return_value(None)
        elif method == "EventGroup":
            for oid, event, _data, _time in p[0]:
                if event == "clicked":
                    emit({"clicked": oid})
            call.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            call.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            call.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            call.return_value(None)

    # --- from the UI -------------------------------------------------------------------------------
    def command(self, j: dict) -> None:
        if j.get("quit"):
            loop.quit()
            return
        if "label" in j and j["label"] != self.label:
            self.label = j["label"]
            guide = "0:00:00" if len(self.label) > 5 else "00:00"
            self._signal(SNI_PATH, "org.kde.StatusNotifierItem", "XAyatanaNewLabel",
                         GLib.Variant("(ss)", (self.label, guide)))
        if "tooltip" in j and j["tooltip"] != self.tooltip:
            self.tooltip = j["tooltip"]
            self._signal(SNI_PATH, "org.kde.StatusNotifierItem", "NewToolTip")
        if "menu" in j and j["menu"] != self.menu:
            self.menu = j["menu"]
            self.revision += 1
            self._signal(MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated", GLib.Variant("(ui)", (self.revision, 0)))


def read_stdin(channel, condition, h: Helper):
    if condition & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
        loop.quit()
        return False
    try:
        status, line, _len, _end = channel.read_line()
    except GLib.Error:
        loop.quit()
        return False
    if status == GLib.IOStatus.EOF or not line:
        loop.quit()
        return False
    try:
        h.command(json.loads(line))
    except (ValueError, TypeError):
        pass
    return True


loop = GLib.MainLoop()

if __name__ == "__main__":
    h = Helper()
    channel = GLib.IOChannel.unix_new(sys.stdin.fileno())
    channel.set_encoding("utf-8")
    GLib.io_add_watch(channel, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP
                      | GLib.IOCondition.ERR, read_stdin, h)
    loop.run()
