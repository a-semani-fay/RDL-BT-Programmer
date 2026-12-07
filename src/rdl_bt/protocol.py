"""The RDL Bluetooth programming protocol.

Summary of the protocol (from RDL's "Instructions for Bluetooth Programming"):

1. Once a serial terminal connects, the unit sends ``~`` when it is ready to
   receive the *program code* (factory default ``1234``).
2. The program code is entered, then the PAIR button on the unit is pressed
   and held for one second.
3. On success the unit prints ``RDL_BT V<firmware>`` followed by all current
   settings, then a ``~#`` prompt.  On failure it prints ``Error!`` and a new
   ``~`` prompt.  After four bad codes the unit restarts and un-pairs.
4. In programming mode, commands are ``XX:<value>``.  The unit asks a
   confirmation question ending in ``Yes/No`` followed by a ``~#`` prompt for
   the setting changes (CN, CC, CP, CM, CD); the answer ``Y`` saves and the
   unit replies ``Done.``.  CS:PRINT and CR:REBOOT do not ask.  Invalid input yields
   ``Error!`` and a new ``~#`` prompt.

   ===========  ==================================  =====================
   Command      Value                               After success
   ===========  ==================================  =====================
   ``CN``       name, 1-32 characters               restarts + un-pairs
   ``CC``       program code, 4-8 digits            stays in programming
   ``CP``       pair code, exactly 4 digits         stays in programming
   ``CM``       ``SIMPLE`` / ``CODE``               restarts + un-pairs
   ``CD``       ``OFF`` / ``NORMAL`` / ``BRIGHT``   stays in programming
   ``CS``       ``PRINT``                           stays in programming
   ``CR``       ``REBOOT``                          restarts + un-pairs
   ===========  ==================================  =====================
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .transport import Transport, TransportError

EOLS = {"crlf": b"\r\n", "cr": b"\r", "lf": b"\n", "none": b""}

PAIR_MODES = ("SIMPLE", "CODE")
DIM_MODES = ("OFF", "NORMAL", "BRIGHT")

# Patterns emitted by the unit.
_ERROR = re.compile(rb"Error!")
_DONE = re.compile(rb"\bDone\b", re.IGNORECASE)
_PROG_PROMPT = re.compile(rb"~#")
_CODE_PROMPT = re.compile(rb"~(?!#)")
_BANNER = re.compile(rb"RDL_BT\s+V\s*([^\s~]*)", re.IGNORECASE)
_CONFIRM = re.compile(rb"\bYes\s*/\s*No\b|\bY\s*/\s*N\b|\bY\s+or\s+N\b", re.IGNORECASE)


class ProtocolError(Exception):
    """The unit replied with something unexpected or did not reply in time."""


class InvalidCodeError(ProtocolError):
    """The unit rejected the program code."""


class CommandRejectedError(ProtocolError):
    """The unit answered ``Error!`` to a programming command."""


# --------------------------------------------------------------------------- #
# Value validation (mirrors the limits in the RDL documentation)
# --------------------------------------------------------------------------- #

def validate_name(name: str) -> str:
    if not 1 <= len(name) <= 32:
        raise ValueError("Name must be 1 to 32 characters long")
    if not all(32 <= ord(c) <= 126 for c in name):
        raise ValueError("Name may only contain printable ASCII characters (letters, digits, symbols, spaces)")
    return name


def validate_program_code(code: str) -> str:
    code = str(code).strip()
    if not (code.isdigit() and code.isascii() and 4 <= len(code) <= 8):
        raise ValueError("Program code must be 4 to 8 digits")
    return code


def validate_pair_code(code: str) -> str:
    code = str(code).strip()
    if not (code.isdigit() and code.isascii() and len(code) == 4):
        raise ValueError("Pair code must be exactly 4 digits")
    return code


def _choice(value: str, choices: tuple[str, ...], what: str) -> str:
    v = value.strip().upper()
    for c in choices:
        # The documentation allows the first letter as an abbreviation.
        if v == c or v == c[0]:
            return c
    raise ValueError(f"{what} must be one of: {', '.join(choices)}")


def validate_pair_mode(mode: str) -> str:
    return _choice(mode, PAIR_MODES, "Pair mode")


def validate_dim_mode(mode: str) -> str:
    return _choice(mode, DIM_MODES, "Dim mode")


@dataclass(frozen=True)
class Setting:
    command: str
    label: str
    restarts: bool  # True if the unit restarts (and un-pairs) after saving


SETTINGS = {
    "name": Setting("CN", "Product name", True),
    "program_code": Setting("CC", "Program code", False),
    "pair_code": Setting("CP", "Pair code", False),
    "pair_mode": Setting("CM", "Pair mode", True),
    "dim": Setting("CD", "Dim mode", False),
}

# Commands the unit asks a Yes/No question for before acting.  CS:PRINT and
# CR:REBOOT act immediately (confirmed on a real unit).
CONFIRMED_COMMANDS = frozenset({"CN", "CC", "CP", "CM", "CD"})

# Order in which settings are applied: everything that keeps the unit in
# programming mode first, restart-causing changes last.
APPLY_ORDER = ("program_code", "pair_code", "dim", "pair_mode", "name")


@dataclass
class SessionInfo:
    firmware: str
    settings_text: str


# --------------------------------------------------------------------------- #
# Session
# --------------------------------------------------------------------------- #

class Programmer:
    """Drives a programming session over a :class:`Transport`."""

    def __init__(
        self,
        transport: Transport,
        eol: bytes = b"\r\n",
        echo: Optional[Callable[[str], None]] = None,
        idle_confirm: float = 2.0,
    ):
        self.t = transport
        self.eol = eol
        self.echo = echo
        self.idle_confirm = idle_confirm
        self._buf = b""
        self.in_programming_mode = False

    # -- low level ----------------------------------------------------------

    def _feed(self, timeout: float) -> bytes:
        data = self.t.read(timeout)
        if data:
            self._buf += data
            if self.echo:
                self.echo(data.decode("ascii", "replace"))
        return data

    def send_line(self, text: str) -> None:
        self.t.write(text.encode("ascii") + self.eol)

    def _expect(self, patterns: dict[str, re.Pattern], timeout: float, idle: Optional[float] = None):
        """Wait until one of ``patterns`` appears in the received data.

        Returns ``(key, text)`` where ``text`` is everything received up to and
        including the match; that data is consumed from the buffer.  If ``idle``
        is given and some data has arrived but nothing more is received for
        ``idle`` seconds without a match, returns ``("idle", text)``.
        """
        deadline = time.monotonic() + timeout
        last_rx = None
        start_len = len(self._buf)
        while True:
            best = None
            for key, pat in patterns.items():
                m = pat.search(self._buf)
                if m and (best is None or m.start() < best[1].start()):
                    best = (key, m)
            if best:
                key, m = best
                text = self._buf[: m.end()]
                self._buf = self._buf[m.end():]
                return key, text.decode("ascii", "replace")
            now = time.monotonic()
            if idle is not None and last_rx is not None and now - last_rx >= idle and len(self._buf) > start_len:
                text, self._buf = self._buf, b""
                return "idle", text.decode("ascii", "replace")
            if now >= deadline:
                raise ProtocolError(
                    "Timed out waiting for the unit. Received so far: "
                    + repr(self._buf.decode("ascii", "replace")[-200:])
                )
            step = min(0.2, max(deadline - now, 0.01))
            if self._feed(step):
                last_rx = time.monotonic()

    def _drain(self, duration: float) -> str:
        end = time.monotonic() + duration
        while time.monotonic() < end:
            try:
                self._feed(min(0.1, max(end - time.monotonic(), 0.01)))
            except TransportError:
                break
        text, self._buf = self._buf, b""
        return text.decode("ascii", "replace")

    # -- high level ---------------------------------------------------------

    def enter_programming_mode(
        self,
        code: str,
        on_press_button: Optional[Callable[[], None]] = None,
        prompt_timeout: float = 20.0,
        button_timeout: float = 90.0,
    ) -> SessionInfo:
        """Wait for ``~``, send the program code and wait for the PAIR button press."""
        code = validate_program_code(code)

        key, _ = self._expect(
            {"code": _CODE_PROMPT, "prog": _PROG_PROMPT}, prompt_timeout
        )
        if key == "code":
            # A '~' might be the first half of '~#'; give it a moment.
            self._drain_pending(0.3)
            if self._buf.startswith(b"#"):
                key = "prog"
                self._buf = self._buf[1:]
        if key == "prog":
            # Already in programming mode (e.g. reconnect without restart).
            self.in_programming_mode = True
            info = self.print_settings()
            return info

        self.send_line(code)
        if on_press_button:
            on_press_button()

        key, text = self._expect({"banner": _BANNER, "error": _ERROR}, button_timeout)
        if key == "error":
            raise InvalidCodeError(
                "The unit rejected the program code. Note: after four invalid attempts the "
                "unit restarts and un-pairs. If the code is lost, perform a factory reset."
            )
        firmware = _BANNER.search(text.encode()).group(1).decode() or "?"
        _, settings = self._expect({"prog": _PROG_PROMPT}, 15.0)
        self.in_programming_mode = True
        return SessionInfo(firmware=firmware, settings_text=_clean(settings[:-2]))

    def _drain_pending(self, duration: float) -> None:
        end = time.monotonic() + duration
        while time.monotonic() < end:
            if self._feed(0.05) == b"" and self._buf:
                break

    def command(self, cmd: str, value: str, restarts: bool = False, timeout: float = 15.0) -> str:
        """Send ``cmd:value``, answer the confirmation question and wait for completion.

        Observed unit behaviour (firmware V1.1)::

            ~#CN:Primary Studio Bluetooth
             Change Name? Primary Studio Bluetooth Yes/No
            ~#Y
            Done.

        i.e. the question is followed by a ``~#`` prompt, the answer is ``Y``
        and success is reported as ``Done.``.  Only the setting-change commands
        (CN, CC, CP, CM, CD) ask; CS:PRINT and CR:REBOOT act immediately.
        Returns the unit's response text.
        """
        if not self.in_programming_mode:
            raise ProtocolError("Not in programming mode")
        self.send_line(f"{cmd}:{value}")
        if cmd.upper() not in CONFIRMED_COMMANDS:
            return self._await_result(cmd, value, restarts, timeout, "")

        # Phase 1: the confirmation question (or an error).
        key, transcript = self._expect(
            {"error": _ERROR, "confirm": _CONFIRM, "prog": _PROG_PROMPT},
            timeout,
            idle=self.idle_confirm,
        )
        if key == "error":
            self._consume_prompt(3.0)
            raise CommandRejectedError(f"The unit rejected '{cmd}:{value}'")
        if key == "confirm":
            # The question is followed by a '~#' prompt; it is the prompt for
            # the answer, not the end of the command, so swallow it.
            transcript += self._consume_prompt(1.0)
        # key is "confirm", "idle" (unrecognised question) or "prog" (the
        # question was not recognised but the unit is awaiting the answer).

        # Phase 2: answer and wait for the outcome.
        self.send_line("Y")
        return self._await_result(cmd, value, restarts, timeout, transcript)

    def _await_result(self, cmd: str, value: str, restarts: bool, timeout: float, transcript: str) -> str:
        """Wait for ``Done.`` / ``~#`` / ``Error!`` (or a restart) after a command."""
        try:
            key, text = self._expect(
                {"error": _ERROR, "done": _DONE, "prog": _PROG_PROMPT}, timeout
            )
        except (ProtocolError, TransportError):
            if restarts:
                # The unit restarted (and dropped the connection) straight away.
                self.in_programming_mode = False
                return _clean(transcript)
            raise
        transcript += text
        if key == "error":
            self._consume_prompt(3.0)
            raise CommandRejectedError(f"The unit rejected '{cmd}:{value}'")
        if restarts:
            self.in_programming_mode = False
            transcript += self._drain(2.0)
            return _clean(transcript)
        if key == "done":
            transcript += self._consume_prompt(5.0)
        return _clean(transcript)

    def _consume_prompt(self, timeout: float) -> str:
        """Consume up to and including the next ``~#`` if it arrives in time."""
        try:
            _, text = self._expect({"prog": _PROG_PROMPT}, timeout)
            return text
        except (ProtocolError, TransportError):
            return ""

    def set(self, setting: str, value: str) -> str:
        s = SETTINGS[setting]
        return self.command(s.command, value, restarts=s.restarts)

    def print_settings(self) -> SessionInfo:
        text = self.command("CS", "PRINT")
        m = _BANNER.search(text.encode())
        fw = "?"
        if m:
            fw = m.group(1).decode() or "?"
            # Keep only what follows the "RDL_BT V1.1" banner line.
            text = text[m.end():]
        else:
            # Drop a possible echo of the command itself.
            text = "\n".join(ln for ln in text.splitlines() if not ln.strip().upper().startswith("CS:"))
        return SessionInfo(firmware=fw, settings_text=_clean(text))

    def reboot(self) -> str:
        # The unit restarts without a question; don't wait long for a reply.
        return self.command("CR", "REBOOT", restarts=True, timeout=5.0)


def _clean(text: str) -> str:
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [ln for ln in lines if ln.strip() and ln.strip() not in ("~", "~#")]
    return "\n".join(lines)
