"""A simulated RDL Bluetooth unit implementing the documented protocol."""

from __future__ import annotations

import time

from rdl_bt.transport import Transport, TransportError

CHOICES = {
    "CM": ("SIMPLE", "CODE"),
    "CD": ("OFF", "NORMAL", "BRIGHT"),
    "CS": ("PRINT",),
    "CR": ("REBOOT",),
}


class FakeUnit(Transport):
    def __init__(self, code="1234", button_pressed=True, confirm_prompt="Save? (Y/N)", echo=False):
        self.settings = {"CN": "RDL_BT_AA", "CC": code, "CP": "0000", "CM": "SIMPLE", "CD": "NORMAL"}
        self.button_pressed = button_pressed
        self.confirm_prompt = confirm_prompt
        self.echo = echo
        self.out = bytearray(b"\r\n~")
        self.line = b""
        self.state = "code"  # code -> prog -> confirm -> prog ... -> restarted
        self.pending = None
        self.bad_attempts = 0
        self.restarted = False
        self.received: list[str] = []

    # Transport API --------------------------------------------------------
    def write(self, data: bytes) -> None:
        if self.restarted:
            raise TransportError("disconnected")
        if self.echo:
            self.out += data
        self.line += data
        while b"\r" in self.line or b"\n" in self.line:
            idx = min(i for i in (self.line.find(b"\r"), self.line.find(b"\n")) if i >= 0)
            entry, self.line = self.line[:idx], self.line[idx + 1:]
            if entry:
                self._handle(entry.decode())

    def read(self, timeout: float) -> bytes:
        if self.out:
            data = bytes(self.out)
            self.out.clear()
            return data
        if self.restarted:
            raise TransportError("disconnected")
        time.sleep(min(timeout, 0.01))
        return b""

    def close(self) -> None:
        pass

    # Device logic ---------------------------------------------------------
    def _settings_dump(self) -> bytes:
        s = self.settings
        return (
            f"Name: {s['CN']}\r\nProgram Code: {s['CC']}\r\nPair Code: {s['CP']}\r\n"
            f"Pair Mode: {s['CM']}\r\nDim Mode: {s['CD']}\r\n"
        ).encode()

    def _handle(self, entry: str) -> None:
        self.received.append(entry)
        if self.state == "code":
            if entry == self.settings["CC"] and self.button_pressed:
                self.state = "prog"
                self.out += b"\r\nRDL_BT V1.2\r\n" + self._settings_dump() + b"~#"
            else:
                self.bad_attempts += 1
                if self.bad_attempts >= 4:
                    self.restarted = True
                else:
                    self.out += b"\r\nError!\r\n~"
        elif self.state == "prog":
            cmd, _, value = entry.partition(":")
            cmd = cmd.upper()
            value = self._normalise(cmd, value)
            if value is None:
                self.out += b"\r\nError!\r\n~#"
                return
            self.pending = (cmd, value)
            self.state = "confirm"
            self.out += f"\r\n{cmd}:{value} {self.confirm_prompt} ".encode()
        elif self.state == "confirm":
            cmd, value = self.pending
            self.state = "prog"
            if entry.upper() != "Y":
                self.out += b"\r\n~#"
                return
            if cmd == "CS":
                self.out += b"\r\nRDL_BT V1.2\r\n" + self._settings_dump() + b"~#"
            elif cmd == "CR":
                self.out += b"\r\nRebooting\r\n"
                self.restarted = True
            else:
                self.settings[cmd] = value
                if cmd in ("CN", "CM"):
                    self.out += b"\r\nSaved. Restarting\r\n"
                    self.restarted = True
                else:
                    self.out += b"\r\nSaved\r\n~#"

    def _normalise(self, cmd: str, value: str):
        if cmd == "CN":
            return value if 1 <= len(value) <= 32 else None
        if cmd == "CC":
            return value if value.isdigit() and 4 <= len(value) <= 8 else None
        if cmd == "CP":
            return value if value.isdigit() and len(value) == 4 else None
        if cmd in CHOICES:
            v = value.upper()
            for c in CHOICES[cmd]:
                if v in (c, c[0]):
                    return c
        return None
