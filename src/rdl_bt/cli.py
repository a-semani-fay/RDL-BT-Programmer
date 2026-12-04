"""Command-line interface: ``rdl-bt``."""

from __future__ import annotations

import argparse
import os
import sys
import threading
from typing import Optional

from . import __version__
from .protocol import (
    APPLY_ORDER,
    EOLS,
    SETTINGS,
    CommandRejectedError,
    InvalidCodeError,
    ProtocolError,
    Programmer,
    SessionInfo,
    validate_dim_mode,
    validate_name,
    validate_pair_code,
    validate_pair_mode,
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

DEFAULT_CODE = "1234"

PAIRING_HELP = """\
How to connect:
  1. Pair the RDL unit with this computer in the system Bluetooth settings
     (see the RDL product data sheet for pairing instructions).
  2. Find the serial port the OS created for it:
       Windows : Settings > Bluetooth > More Bluetooth settings > COM Ports
                 (use the 'Outgoing' port, e.g. COM5)
       macOS   : /dev/cu.<unit name>  (e.g. /dev/cu.RDL_BT_xx)
       Linux   : sudo rfcomm bind 0 <MAC address> 1   ->  /dev/rfcomm0
                 or skip the port and use --address <MAC address>
     `rdl-bt ports` lists the serial ports on this computer.
  3. Run e.g.  rdl-bt show --port COM5
"""


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _info(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _open_transport(args) -> Transport:
    if args.address:
        return RfcommTransport(args.address, channel=args.channel)
    if args.port:
        return SerialTransport(args.port, baudrate=args.baud)
    raise SystemExit("error: specify the unit with --port PORT or --address MAC\n\n" + PAIRING_HELP)


def _make_programmer(args, transport: Transport) -> Programmer:
    echo = (lambda s: sys.stderr.write(s) or sys.stderr.flush()) if args.verbose else None
    return Programmer(transport, eol=EOLS[args.eol], echo=echo)


def _press_button_prompt() -> None:
    _info("")
    _info(">>> Program code sent. Now PRESS AND HOLD the PAIR button on the RDL unit")
    _info(">>> for about 1 second, then release it.")
    _info("")


def _connect_and_enter(args, transport: Transport) -> tuple[Programmer, SessionInfo]:
    prog = _make_programmer(args, transport)
    _info("Waiting for the unit's '~' prompt (the unit's LED should turn orange)...")
    info = prog.enter_programming_mode(
        args.code,
        on_press_button=_press_button_prompt,
        prompt_timeout=args.timeout,
        button_timeout=args.button_timeout,
    )
    _info(f"Programming mode active (firmware V{info.firmware}).")
    return prog, info


def _confirm(question: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        _info("Refusing to continue without confirmation (use --yes in scripts).")
        return False
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _validated(fn, value, label):
    try:
        return fn(value)
    except ValueError as e:
        raise SystemExit(f"error: {label}: {e}")


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #

def cmd_ports(args) -> int:
    ports = list_serial_ports()
    if not ports:
        print("No serial ports found.")
    for dev, desc, is_bt in ports:
        if args.all or is_bt or not any(p[2] for p in ports):
            flag = "  [bluetooth]" if is_bt else ""
            print(f"{dev:<32} {desc}{flag}")
    print()
    print(PAIRING_HELP)
    if rfcomm_supported():
        print("Direct connection by Bluetooth address (--address) is supported on this platform.")
    return 0


def cmd_show(args) -> int:
    with _open_transport(args) as t:
        prog, info = _connect_and_enter(args, t)
        print(info.settings_text or "(the unit did not print any settings)")
        if args.reboot:
            _info("Rebooting unit...")
            prog.reboot()
    return 0


def cmd_set(args) -> int:
    changes: dict[str, str] = {}
    if args.name is not None:
        changes["name"] = _validated(validate_name, args.name, "--name")
    if args.new_code is not None:
        changes["program_code"] = _validated(validate_program_code, args.new_code, "--new-code")
    if args.pair_code is not None:
        changes["pair_code"] = _validated(validate_pair_code, args.pair_code, "--pair-code")
    if args.pair_mode is not None:
        changes["pair_mode"] = _validated(validate_pair_mode, args.pair_mode, "--pair-mode")
    if args.dim is not None:
        changes["dim"] = _validated(validate_dim_mode, args.dim, "--dim")

    if not changes:
        raise SystemExit("error: nothing to change; give at least one of "
                         "--name, --new-code, --pair-code, --pair-mode, --dim")

    restarting = [k for k in changes if SETTINGS[k].restarts]
    if len(restarting) > 1:
        raise SystemExit(
            "error: --name and --pair-mode each make the unit restart and un-pair, so they "
            "cannot be applied in one session.\nRun `rdl-bt set` with one of them, re-pair the "
            "unit, then run it again with the other."
        )

    print("The following changes will be made:")
    for key in APPLY_ORDER:
        if key in changes:
            print(f"  {SETTINGS[key].label:<14} -> {changes[key]}")
    if "program_code" in changes:
        print("  ! Write the new program code down. If it is lost, a factory reset is required.")
    if restarting:
        print("  ! The unit will restart and un-pair afterwards; you will need to pair it again.")
    if not _confirm("Proceed?", args.yes):
        _info("Aborted; nothing was changed.")
        return 1

    with _open_transport(args) as t:
        prog, info = _connect_and_enter(args, t)
        print("Current settings:")
        print(_indent(info.settings_text))
        for key in APPLY_ORDER:
            if key not in changes:
                continue
            s = SETTINGS[key]
            _info(f"Setting {s.label} ({s.command}:{changes[key]})...")
            prog.set(key, changes[key])
            print(f"  {s.label} set to {changes[key]}")
        if not restarting:
            final = prog.print_settings()
            print("New settings:")
            print(_indent(final.settings_text))
            if args.reboot:
                _info("Rebooting unit...")
                prog.reboot()
        else:
            print("The unit is restarting. Remove ('forget') it in your Bluetooth settings and pair it again.")
    return 0


def cmd_reboot(args) -> int:
    with _open_transport(args) as t:
        prog, _ = _connect_and_enter(args, t)
        prog.reboot()
        print("Reboot command sent; the unit will restart and un-pair.")
    return 0


def cmd_terminal(args) -> int:
    """A minimal line-based serial terminal for manual programming."""
    with _open_transport(args) as t:
        stop = threading.Event()
        eol = EOLS[args.eol]

        def reader():
            while not stop.is_set():
                try:
                    data = t.read(0.2)
                except TransportError as e:
                    if not stop.is_set():
                        _info(f"\n[connection lost: {e}]")
                    stop.set()
                    break
                if data:
                    sys.stdout.write(data.decode("ascii", "replace"))
                    sys.stdout.flush()

        th = threading.Thread(target=reader, daemon=True)
        th.start()
        _info("Connected. Type a line and press Enter to send it. Ctrl+C or Ctrl+D (Ctrl+Z Enter on Windows) to quit.")
        _info("Enter the program code at the '~' prompt, then press the PAIR button on the unit.")
        try:
            while not stop.is_set():
                try:
                    line = input()
                except EOFError:
                    break
                if stop.is_set():
                    break
                t.write(line.encode("ascii", "replace") + eol)
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            th.join(timeout=1)
    return 0


def cmd_menu(args) -> int:
    from .menu import Menu

    return Menu(
        eol=EOLS[args.eol],
        port=args.port,
        address=args.address,
        code=args.code,
        verbose=args.verbose,
        prompt_timeout=args.timeout,
        button_timeout=args.button_timeout,
    ).run()


def _indent(text: str) -> str:
    return "\n".join("  " + ln for ln in (text or "(none)").splitlines())


# --------------------------------------------------------------------------- #
# argument parsing
# --------------------------------------------------------------------------- #

def _add_connection_args(p: argparse.ArgumentParser, needs_code: bool = True) -> None:
    g = p.add_argument_group("connection")
    g.add_argument("-p", "--port", help="Bluetooth serial port of the paired unit (e.g. COM5, /dev/cu.RDL_BT_xx, /dev/rfcomm0)")
    g.add_argument("-a", "--address", help="Bluetooth MAC address for a direct RFCOMM connection (Linux/Windows only)")
    g.add_argument("--channel", type=int, default=1, help="RFCOMM channel for --address (default: 1)")
    g.add_argument("--baud", type=int, default=115200, help="baud rate for --port (normally ignored by Bluetooth ports; default: 115200)")
    g.add_argument("--eol", choices=list(EOLS), default="crlf", help="line ending sent after each entry (default: crlf)")
    if needs_code:
        g.add_argument("-c", "--code", default=os.environ.get("RDL_BT_CODE", DEFAULT_CODE),
                       help="current program code (default: $RDL_BT_CODE or factory default 1234)")
        g.add_argument("--timeout", type=float, default=20.0, help="seconds to wait for the unit's '~' prompt (default: 20)")
        g.add_argument("--button-timeout", type=float, default=90.0,
                       help="seconds to wait for the PAIR button press after sending the code (default: 90)")
    g.add_argument("-v", "--verbose", action="store_true", help="echo everything the unit sends")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rdl-bt",
        description="Program RDL (Radio Design Labs) Bluetooth units over a Bluetooth serial connection.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Run without a command for the guided, menu-driven mode.\n\n" + PAIRING_HELP,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("menu", help="guided, menu-driven mode (the default when run with no arguments)")
    _add_connection_args(p)
    p.set_defaults(func=cmd_menu)

    p = sub.add_parser("ports", help="list serial ports and show how to connect to a unit")
    p.add_argument("--all", action="store_true", help="list all serial ports, not just Bluetooth ones")
    p.set_defaults(func=cmd_ports)

    p = sub.add_parser("show", help="enter programming mode and print the current settings")
    _add_connection_args(p)
    p.add_argument("--reboot", action="store_true", help="reboot the unit afterwards to leave programming mode")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser(
        "set",
        help="change one or more settings",
        description="Change settings on the unit. Settings that keep the unit in programming mode are applied "
                    "first; --name or --pair-mode (which restart and un-pair the unit) are applied last.",
    )
    _add_connection_args(p)
    s = p.add_argument_group("settings")
    s.add_argument("-n", "--name", help="product name shown when pairing (1-32 characters)  [CN]")
    s.add_argument("--new-code", metavar="CODE", help="new program code (4-8 digits)  [CC]")
    s.add_argument("--pair-code", metavar="CODE", help="pair code (4 digits; used when pair mode is CODE)  [CP]")
    s.add_argument("--pair-mode", metavar="MODE", help="SIMPLE (no code) or CODE (require pair code)  [CM]")
    s.add_argument("--dim", metavar="MODE", help="LED brightness: OFF, NORMAL or BRIGHT  [CD]")
    p.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    p.add_argument("--reboot", action="store_true",
                   help="reboot the unit afterwards to leave programming mode (when no restart happens anyway)")
    p.set_defaults(func=cmd_set)

    p = sub.add_parser("reboot", help="reboot the unit (no settings are changed)  [CR]")
    _add_connection_args(p)
    p.set_defaults(func=cmd_reboot)

    p = sub.add_parser("terminal", help="interactive serial terminal for manual programming")
    _add_connection_args(p, needs_code=False)
    p.set_defaults(func=cmd_terminal)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        if sys.stdin.isatty():
            # No command given: start the guided menu.
            args = parser.parse_args(["menu"])
        else:
            parser.print_help()
            return 2
    if getattr(args, "code", None) is not None:
        args.code = _validated(validate_program_code, args.code, "--code")
    try:
        return args.func(args)
    except InvalidCodeError as e:
        _info(f"error: {e}")
        return 3
    except CommandRejectedError as e:
        _info(f"error: {e}")
        return 4
    except (ProtocolError, TransportError) as e:
        _info(f"error: {e}")
        return 5
    except KeyboardInterrupt:
        _info("\nInterrupted.")
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
