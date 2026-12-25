"""A virtual keyboard for real key presses (Linux uinput; no extra packages).

The user needs write access to /dev/uinput (often granted with an ACL to the logged-in user). The device shows up in
GNOME through libinput like a real keyboard, so shortcuts are caught by GNOME Shell itself. Leaving the `with`
block removes the device and releases any key still held.
"""
from __future__ import annotations

import fcntl
import os
import struct
import time

UI_SET_EVBIT, UI_SET_KEYBIT, UI_DEV_CREATE, UI_DEV_DESTROY = 0x40045564, 0x40045565, 0x5501, 0x5502
EV_SYN, EV_KEY, SYN_REPORT = 0, 1, 0
KEYS = {"super": 125, "shift": 42, "alt": 56, "ctrl": 29, "r": 19, "f9": 67, "f10": 68, "f11": 87, "f12": 88}


def available() -> bool:
    return os.access("/dev/uinput", os.W_OK)


class VirtualKeyboard:
    def __enter__(self):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        self.held: list[int] = []
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        for k in KEYS.values():
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
        name = b"Lyresbird test keyboard"
        os.write(self.fd, struct.pack("80sHHHHi", name, 0x03, 0x1d6b, 0x5e55, 1, 0) + b"\0" * (64 * 4 * 4))
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        time.sleep(1.5)   # let libinput / mutter pick up the device
        return self

    def _event(self, kind, code, value):
        t = time.time()
        os.write(self.fd, struct.pack("llHHi", int(t), int((t % 1) * 1e6), kind, code, value))

    def key(self, code: int, down: bool):
        self._event(EV_KEY, code, 1 if down else 0)
        self._event(EV_SYN, SYN_REPORT, 0)
        if down:
            self.held.append(code)
        elif code in self.held:
            self.held.remove(code)

    def press(self, *names: str, hold: float = 0.06):
        codes = [KEYS[n] for n in names]
        try:
            for k in codes:
                self.key(k, True)
                time.sleep(0.02)
            time.sleep(hold)
        finally:
            for k in reversed(codes):
                self.key(k, False)
                time.sleep(0.02)

    def __exit__(self, *_):
        for k in list(self.held):
            try:
                self.key(k, False)
            except OSError:
                pass
        time.sleep(0.2)
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        finally:
            os.close(self.fd)
