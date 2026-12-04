"""Guided, menu-driven interface: ``rdl-bt`` (no arguments) or ``rdl-bt menu``.

Only plain ``input()``/``print()`` are used, so it behaves the same in
Windows Terminal / cmd / PowerShell, macOS Terminal and Linux terminals and
needs no extra dependencies.
"""

from __future__ import annotations

import re
import sys
from typing import Callable, Optional

from .protocol import (
    DIM_MODES,
    PAIR_MODES,
    SETTINGS,
    CommandRejectedError,
    InvalidCodeError,
    ProtocolError,
    Programmer,
    SessionInfo,
    validate_name,
    validate_pair_code,
    validate_program_code,
)
from .transport import (
    RfcommTransport,
    SerialTransport,
    Transport,
    TransportError,
    list_serial_ports,
    rfcomm_supported,
)

LINE = "-" * 64

PAIR_HELP = """\
HOW TO CONNECT TO AN RDL BLUETOOTH UNIT

 1. Pair the unit with this computer in the system Bluetooth settings.
    (Pairing instructions are on the RDL product data sheet.)
 2. The computer then creates a Bluetooth serial port for the unit:
      Windows : Settings > Bluetooth & devices > More Bluetooth settings
                > COM Ports tab. Use the 'Outgoing' port (e.g. COM5).
      macOS   : /dev/cu.<unit name>   (e.g. /dev/cu.RDL_BT_xx)
      Linux   : run  sudo rfcomm bind 0 <MAC address> 1  -> /dev/rfcomm0
                (or choose 'Connect by Bluetooth address' in this menu)
 3. Pick that port from the list. When connected, the unit's green LED
    turns orange.

If you renamed a unit, 'forget' the old name in Bluetooth settings and
pair again before connecting."""

SETTINGS_HELP = """\
WHAT EACH SETTING DOES

 Product name   Name shown to phones/computers when pairing (1-32 chars).
                Saving it RESTARTS the unit and un-pairs it.
 Program code   Code needed to enter programming mode (4-8 digits).
                Factory default 1234. Keep a record of it!
 Pair code      4-digit code a device must enter to pair, only used when
                pair mode is CODE. Factory default 0000.
 Pair mode      SIMPLE = anyone can pair without a code.
                CODE   = the pair code is required to pair.
                Saving it RESTARTS the unit and un-pairs it.
 LED dim mode   NORMAL = LEDs dim ~5 s after pairing / when idle.
                BRIGHT = LEDs always at full brightness.
                OFF    = LEDs off (SYNC LED excluded).

FORGOT THE PROGRAM CODE? FACTORY RESET:
 1. Remove the unit from its wall box.
 2. Disconnect and reconnect its power.
 3. Press and hold the recessed, unlabeled reset button (top of the unit,
    in line with the PAIR button) until the green LED starts flashing.
 4. When the green LED stops flashing, the unit reboots with factory
    defaults (name RDL_BT_**, program code 1234, pair code 0000,
    pair mode SIMPLE, dim NORMAL).

Note: after FOUR wrong program codes the unit restarts and un-pairs."""

DIM_DESCRIPTIONS = {
    "NORMAL": "dim after ~5 s of inactivity (factory default)",
    "BRIGHT": "always full brightness",
    "OFF": "LEDs off (SYNC LED excluded)",
}
PAIR_MODE_DESCRIPTIONS = {
    "SIMPLE": "pair without a code (factory default)",
    "CODE": "require the pair code to pair",
}

MAX_CODE_ATTEMPTS = 4


class _Quit(Exception):
    pass


class _Restarted(Exception):
    """The unit restarted; the session is over."""


_SETTING_LINE = [
    ("program_code", re.compile(r"^\s*prog\w*\s*code\s*[:=]?\s*(.*?)\s*$", re.I)),
    ("pair_code", re.compile(r"^\s*pair\w*\s*code\s*[:=]?\s*(.*?)\s*$", re.I)),
    ("pair_mode", re.compile(r"^\s*pair\w*\s*mode\s*[:=]?\s*(.*?)\s*$", re.I)),
    ("dim", re.compile(r"^\s*dim\w*(?:\s*mode)?\s*[:=]?\s*(.*?)\s*$", re.I)),
    ("name", re.compile(r"^\s*(?:product\s*)?name\s*[:=]?\s*(.*?)\s*$", re.I)),
]


def parse_settings(text: str) -> dict[str, str]:
    """Best-effort extraction of current values from the unit's settings printout.

    Firmware V1.1 prints e.g.::

        Name RDL_BT
        Program Code 1234
        Pair Code 0000
        Pair Mode Simple
        Dim Mode  Normal
    """
    result: dict[str, str] = {}
    for line in text.splitlines():
        for key, pat in _SETTING_LINE:
            m = pat.match(line)
            if m:
                if key not in result and m.group(1):
                    value = m.group(1)
                    if key in ("pair_mode", "dim"):
                        value = value.upper()
                    result[key] = value
                break
    return result


class Menu:
    def __init__(
        self,
        inp: Callable[[str], str] = input,
        out: Callable[[str], None] = print,
        open_transport: Optional[Callable[[dict], Transport]] = None,
        list_ports: Callable[[], list] = list_serial_ports,
        eol: bytes = b"\r\n",
        port: Optional[str] = None,
        address: Optional[str] = None,
        code: Optional[str] = None,
        verbose: bool = False,
        prompt_timeout: float = 20.0,
        button_timeout: float = 90.0,
        idle_confirm: float = 2.0,
    ):
        self._inp = inp
        self.out = out
        self._open = open_transport or self._default_open
        self._list_ports = list_ports
        self.eol = eol
        self.preset = {"port": port} if port else {"address": address} if address else None
        self.code = code
        self.verbose = verbose
        self.prompt_timeout = prompt_timeout
        self.button_timeout = button_timeout
        self.idle_confirm = idle_confirm

    # -- tiny I/O helpers --------------------------------------------------

    def ask(self, prompt: str) -> str:
        try:
            return self._inp(prompt).strip()
        except EOFError:
            raise _Quit()

    def pause(self) -> None:
        self.ask("\nPress Enter to continue...")

    def title(self, text: str) -> None:
        self.out("")
        self.out(LINE)
        self.out(f" {text}")
        self.out(LINE)

    def choose(self, options: list[tuple[str, str]], prompt: str = "Choose an option") -> str:
        """Show ``(key, label)`` options and return the chosen key (lower case)."""
        for key, label in options:
            self.out(f"  [{key}] {label}")
        valid = {k.lower() for k, _ in options}
        while True:
            answer = self.ask(f"\n{prompt}: ").lower()
            if answer in valid:
                return answer
            self.out(f"  Please enter one of: {', '.join(k for k, _ in options)}")

    def yes_no(self, question: str, default: bool = False) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        while True:
            a = self.ask(f"{question} {hint} ").lower()
            if not a:
                return default
            if a in ("y", "yes"):
                return True
            if a in ("n", "no"):
                return False

    def ask_value(self, prompt: str, validator: Callable[[str], str]) -> Optional[str]:
        """Ask until the value is valid. Blank input cancels (returns None)."""
        while True:
            raw = self.ask(f"{prompt} (blank to cancel): ")
            if not raw:
                return None
            try:
                return validator(raw)
            except ValueError as e:
                self.out(f"  ! {e}. Try again.")

    # -- main loop -----------------------------------------------------------

    def run(self) -> int:
        self.out("")
        self.out("=" * 64)
        self.out("  RDL Bluetooth Unit Programmer")
        self.out("  Type the letter/number in [brackets] and press Enter.")
        self.out("=" * 64)
        try:
            while True:
                target = self.preset or self.choose_connection()
                self.preset = None
                if target is None:
                    break
                self.session(target)
        except (_Quit, KeyboardInterrupt):
            self.out("")
        self.out("Goodbye.")
        return 0

    # -- connection screen ---------------------------------------------------

    def choose_connection(self) -> Optional[dict]:
        while True:
            self.title("CONNECT TO A UNIT")
            try:
                ports = self._list_ports()
            except TransportError as e:
                self.out(f"  Could not list serial ports: {e}")
                ports = []
            ports = sorted(ports, key=lambda p: (not p[2], p[0]))
            options: list[tuple[str, str]] = []
            if ports:
                self.out(" Serial ports found on this computer (Bluetooth ones first):\n")
                for i, (dev, desc, is_bt) in enumerate(ports, 1):
                    tag = "  <- Bluetooth" if is_bt else ""
                    options.append((str(i), f"{dev}  {desc}{tag}"))
            else:
                self.out(" No serial ports found. Is the unit paired? (see [h])\n")
            options.append(("m", "Type a port name manually"))
            if rfcomm_supported():
                options.append(("a", "Connect by Bluetooth address (MAC)"))
            options += [
                ("r", "Refresh the port list"),
                ("h", "How do I connect / pair a unit?"),
                ("i", "What does each setting do? / Factory reset"),
                ("q", "Quit"),
            ]
            choice = self.choose(options)
            if choice == "q":
                return None
            if choice == "r":
                continue
            if choice == "h":
                self.out("")
                self.out(PAIR_HELP)
                self.pause()
                continue
            if choice == "i":
                self.out("")
                self.out(SETTINGS_HELP)
                self.pause()
                continue
            if choice == "m":
                port = self.ask("Port name (e.g. COM5, /dev/cu.RDL_BT_xx, /dev/rfcomm0): ")
                if port:
                    return {"port": port}
                continue
            if choice == "a":
                addr = self.ask("Bluetooth address (e.g. 00:11:22:33:44:55): ")
                if addr:
                    return {"address": addr}
                continue
            return {"port": ports[int(choice) - 1][0]}

    def _default_open(self, target: dict) -> Transport:
        if "address" in target:
            return RfcommTransport(target["address"])
        return SerialTransport(target["port"])

    # -- programming session -------------------------------------------------

    def session(self, target: dict) -> None:
        where = target.get("port") or target.get("address")
        self.out(f"\nConnecting to {where}...")
        try:
            transport = self._open(target)
        except TransportError as e:
            self.out(f"  ! {e}")
            self.out("  Check that the unit is paired, powered and in range, and that no")
            self.out("  other program (or phone) is connected to it.")
            self.pause()
            return
        echo = (lambda s: (sys.stderr.write(s), sys.stderr.flush())) if self.verbose else None
        prog = Programmer(transport, eol=self.eol, echo=echo, idle_confirm=self.idle_confirm)
        try:
            info = self.login(prog)
            if info is None:
                return
            self.main_menu(prog, info)
        except _Restarted:
            self.pause()
        except (TransportError, ProtocolError) as e:
            self.out(f"\n  ! Communication problem: {e}")
            self.out("  Returning to the connection screen.")
            self.pause()
        finally:
            transport.close()

    def login(self, prog: Programmer) -> Optional[SessionInfo]:
        self.out("Connected. Waiting for the unit to be ready (its LED should turn orange)...")
        attempts = 0
        while True:
            default = self.code or "1234"
            code = self.ask(f"\nEnter the unit's PROGRAM CODE [{default}]: ") or default
            try:
                code = validate_program_code(code)
            except ValueError as e:
                self.out(f"  ! {e}.")
                continue

            def press():
                self.out("")
                self.out("  >>> Now PRESS AND HOLD the PAIR button on the unit for 1 second,")
                self.out("  >>> then release it. Waiting...")

            try:
                info = prog.enter_programming_mode(
                    code, on_press_button=press,
                    prompt_timeout=self.prompt_timeout, button_timeout=self.button_timeout,
                )
            except InvalidCodeError:
                attempts += 1
                left = MAX_CODE_ATTEMPTS - attempts
                self.out(f"\n  ! The unit rejected program code {code}.")
                if left <= 0:
                    self.out("  The unit has now restarted and un-paired (4 wrong codes).")
                    raise _Restarted()
                self.out(f"  Attempts left before the unit restarts and un-pairs: {left}")
                self.out("  If you don't know the code, a factory reset is needed (menu option [i]).")
                if not self.yes_no("Try another code?"):
                    return None
                continue
            self.code = code
            self.out(f"\n  Programming mode active. Firmware V{info.firmware}.")
            return info

    # -- main menu -----------------------------------------------------------

    def main_menu(self, prog: Programmer, info: SessionInfo) -> None:
        current = parse_settings(info.settings_text)
        self.show_settings(info.settings_text)
        while True:
            self.title("MAIN MENU  (unit is in programming mode)")
            choice = self.choose([
                ("1", "View current settings"),
                ("2", f"Change product name        {self._cur(current, 'name')}  (unit restarts)"),
                ("3", f"Change LED dim mode        {self._cur(current, 'dim')}"),
                ("4", f"Change pair mode           {self._cur(current, 'pair_mode')}  (unit restarts)"),
                ("5", f"Change pair code           {self._cur(current, 'pair_code')}"),
                ("6", f"Change program code        {self._cur(current, 'program_code')}"),
                ("7", "Reboot the unit (keeps settings, ends session)"),
                ("i", "What does each setting do? / Factory reset"),
                ("q", "Disconnect"),
            ])
            try:
                if choice == "1":
                    info = prog.print_settings()
                    current = parse_settings(info.settings_text) or current
                    self.show_settings(info.settings_text)
                elif choice == "2":
                    self.change_name(prog, current)
                elif choice == "3":
                    self.change_choice(prog, current, "dim", DIM_MODES, DIM_DESCRIPTIONS)
                elif choice == "4":
                    self.change_choice(prog, current, "pair_mode", PAIR_MODES, PAIR_MODE_DESCRIPTIONS)
                elif choice == "5":
                    self.change_pair_code(prog, current)
                elif choice == "6":
                    self.change_program_code(prog, current)
                elif choice == "7":
                    if self.yes_no("Reboot the unit now? It will un-pair from this computer."):
                        prog.reboot()
                        self.out("\n  Reboot command sent. The unit is restarting.")
                        raise _Restarted()
                elif choice == "i":
                    self.out("")
                    self.out(SETTINGS_HELP)
                    self.pause()
                elif choice == "q":
                    self.out("\n  Disconnecting. The unit leaves programming mode; settings are kept.")
                    return
            except CommandRejectedError as e:
                self.out(f"\n  ! {e}. Nothing was changed.")

    @staticmethod
    def _cur(current: dict, key: str) -> str:
        return f"(now: {current[key]})" if key in current else ""

    def show_settings(self, text: str) -> None:
        self.title("CURRENT SETTINGS")
        self.out(text or "  (the unit did not print any settings)")

    # -- individual changes --------------------------------------------------

    def _apply(self, prog: Programmer, current: dict, key: str, value: str) -> None:
        s = SETTINGS[key]
        self.out(f"\n  Sending {s.command}:{value} ...")
        prog.set(key, value)
        current[key] = value
        self.out(f"  Done: {s.label} is now {value}.")
        if s.restarts:
            self.out("")
            self.out("  The unit is restarting and has un-paired from this computer.")
            self.out("  Next steps: 'forget'/remove the unit in your Bluetooth settings,")
            self.out("  pair it again, then reconnect here if you want to change more.")
            raise _Restarted()

    def _restart_warning(self) -> None:
        self.out("\n  NOTE: saving this makes the unit RESTART and UN-PAIR. Make any other")
        self.out("  changes (dim mode, codes) first, as you will need to re-pair afterwards.")

    def change_name(self, prog: Programmer, current: dict) -> None:
        self.title("CHANGE PRODUCT NAME")
        self.out(" The name phones and computers see when pairing. 1-32 characters,")
        self.out(" letters, digits, spaces and symbols allowed. Example: Conference Rm 2")
        if "name" in current:
            self.out(f" Current name: {current['name']}")
        self._restart_warning()
        value = self.ask_value("\nNew name", validate_name)
        if value is None:
            return
        if self.yes_no(f"Rename the unit to '{value}'?"):
            self._apply(prog, current, "name", value)

    def change_choice(self, prog, current, key, choices, descriptions) -> None:
        s = SETTINGS[key]
        self.title(f"CHANGE {s.label.upper()}")
        if key in current:
            self.out(f" Current: {current[key]}\n")
        if s.restarts:
            self._restart_warning()
            self.out("")
        options = [(str(i), f"{c:<7} - {descriptions[c]}") for i, c in enumerate(choices, 1)]
        options.append(("c", "Cancel"))
        pick = self.choose(options)
        if pick == "c":
            return
        value = choices[int(pick) - 1]
        if key == "pair_mode" and value == "CODE":
            self.out("\n  Devices will need the PAIR CODE"
                     + (f" ({current['pair_code']})" if "pair_code" in current else "")
                     + " to pair. Set the pair code first if needed (main menu [5]).")
        if self.yes_no(f"Set {s.label.lower()} to {value}?", default=not s.restarts):
            self._apply(prog, current, key, value)

    def change_pair_code(self, prog, current) -> None:
        self.title("CHANGE PAIR CODE")
        self.out(" 4-digit code devices must enter to pair. Only used when the pair")
        self.out(" mode is CODE." + (f" Current pair mode: {current['pair_mode']}" if "pair_mode" in current else ""))
        value = self.ask_value("\nNew pair code (4 digits)", validate_pair_code)
        if value is None:
            return
        if self.yes_no(f"Set pair code to {value}?", default=True):
            self._apply(prog, current, "pair_code", value)

    def change_program_code(self, prog, current) -> None:
        self.title("CHANGE PROGRAM CODE")
        self.out(" The code required to enter programming mode (4-8 digits).")
        self.out(" WRITE IT DOWN. If it is lost, the unit must be factory reset.")
        value = self.ask_value("\nNew program code", validate_program_code)
        if value is None:
            return
        again = self.ask("Type the new program code again to confirm: ")
        if again != value:
            self.out("  ! The codes do not match. Nothing was changed.")
            return
        if self.yes_no(f"Change the program code to {value}?"):
            self._apply(prog, current, "program_code", value)
            self.code = value
            self.out(f"  Remember: the program code is now {value}.")
