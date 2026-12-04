"""Byte transports used to talk to an RDL Bluetooth unit.

Two transports are provided:

* :class:`SerialTransport` - the Bluetooth serial (SPP) port the operating
  system creates once the unit is paired (``COM5`` on Windows,
  ``/dev/cu.RDL_BT_xx`` on macOS, ``/dev/rfcomm0`` on Linux).  Works everywhere.
* :class:`RfcommTransport` - a direct RFCOMM socket to the unit's Bluetooth
  address.  Only available where Python exposes ``socket.AF_BLUETOOTH``
  (Linux and Windows builds of CPython; not macOS).
"""

from __future__ import annotations

import socket
import time


class TransportError(Exception):
    """Raised when the connection to the unit cannot be opened or is lost."""


class Transport:
    """Minimal interface the protocol layer relies on."""

    def write(self, data: bytes) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def read(self, timeout: float) -> bytes:  # pragma: no cover - interface
        """Return whatever bytes arrive within ``timeout`` seconds (may be empty)."""
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def __enter__(self) -> "Transport":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class SerialTransport(Transport):
    def __init__(self, port: str, baudrate: int = 115200):
        try:
            import serial  # type: ignore
        except ImportError as e:  # pragma: no cover - dependency is declared
            raise TransportError("pyserial is required: pip install pyserial") from e
        self._serial_mod = serial
        try:
            self._ser = serial.Serial(port=port, baudrate=baudrate, timeout=0.1, write_timeout=10)
        except (serial.SerialException, OSError, ValueError) as e:
            raise TransportError(f"Could not open serial port {port!r}: {e}") from e

    def write(self, data: bytes) -> None:
        try:
            self._ser.write(data)
            self._ser.flush()
        except (self._serial_mod.SerialException, OSError) as e:
            raise TransportError(f"Write failed: {e}") from e

    def read(self, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        try:
            while True:
                waiting = self._ser.in_waiting
                chunk = self._ser.read(waiting or 1)
                if chunk:
                    # Pick up anything that arrived right behind the first byte.
                    more = self._ser.in_waiting
                    if more:
                        chunk += self._ser.read(more)
                    return chunk
                if time.monotonic() >= deadline:
                    return b""
        except (self._serial_mod.SerialException, OSError) as e:
            raise TransportError(f"Read failed: {e}") from e

    def close(self) -> None:
        try:
            self._ser.close()
        except Exception:
            pass


def rfcomm_supported() -> bool:
    return hasattr(socket, "AF_BLUETOOTH") and hasattr(socket, "BTPROTO_RFCOMM")


class RfcommTransport(Transport):
    def __init__(self, address: str, channel: int = 1, connect_timeout: float = 15.0):
        if not rfcomm_supported():
            raise TransportError(
                "Direct Bluetooth RFCOMM connections are not supported by Python on this "
                "platform (e.g. macOS). Pair the unit in system settings and use --port "
                "with the Bluetooth serial port instead (see `rdl-bt ports`)."
            )
        try:
            self._sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            self._sock.settimeout(connect_timeout)
            self._sock.connect((address, channel))
        except OSError as e:
            raise TransportError(f"Could not connect to {address} channel {channel}: {e}") from e

    def write(self, data: bytes) -> None:
        try:
            self._sock.sendall(data)
        except OSError as e:
            raise TransportError(f"Write failed: {e}") from e

    def read(self, timeout: float) -> bytes:
        self._sock.settimeout(max(timeout, 0.001))
        try:
            data = self._sock.recv(4096)
        except socket.timeout:
            return b""
        except OSError as e:
            raise TransportError(f"Read failed: {e}") from e
        if data == b"":
            raise TransportError("Connection closed by the unit")
        return data

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass


def list_serial_ports() -> list[tuple[str, str, bool]]:
    """Return ``(device, description, looks_like_bluetooth)`` for each serial port."""
    try:
        from serial.tools import list_ports  # type: ignore
    except ImportError as e:  # pragma: no cover
        raise TransportError("pyserial is required: pip install pyserial") from e
    result = []
    for p in sorted(list_ports.comports(), key=lambda p: p.device):
        text = " ".join(str(x) for x in (p.device, p.description, p.hwid, p.name) if x)
        lowered = text.lower()
        is_bt = any(k in lowered for k in ("bluetooth", "rfcomm", "bthenum", "rdl_bt", "rdl-bt"))
        result.append((p.device, p.description or "", is_bt))
    return result
