"""USB CDC transport — wraps serial_asyncio (extracted from serial_conn.py)."""

import asyncio
import glob
import logging

import serial_asyncio

from . import config, protocol
from .transport import Transport

log = logging.getLogger(__name__)


class UsbTransport(Transport):
    is_own_flipper = True  # it is plugged in

    def __init__(self):
        self._reader = None
        self._writer = None
        self._pending = b""  # read during the handshake, handed to readline()
        self._last_problem = ""

    # ── Transport interface ────────────────────────────────────────

    async def connect(self) -> bool:
        self._pending = b""
        port = self._detect_port()
        if not port:
            self._problem("USB: no Flipper serial port found")
            return False
        try:
            self._reader, self._writer = await serial_asyncio.open_serial_connection(
                url=port, baudrate=config.SERIAL_BAUD
            )
        except Exception as e:
            log.error("USB: connect failed on %s: %s", port, e)
            return False
        # With the app closed or running on BLE the port is the Flipper CLI.
        # Staying on it would keep the bridge off BLE until the cable is pulled.
        if not await self._handshake():
            self._problem(f"USB: Claude Buddy is not answering on {port}")
            self.close()
            return False
        self._last_problem = ""
        log.info("USB: connected on %s", port)
        return True

    async def readline(self) -> bytes:
        if self._pending:
            line, sep, self._pending = self._pending.partition(b"\n")
            return line + sep if sep else line + await self._reader.readline()
        return await self._reader.readline()

    async def write(self, data: bytes) -> None:
        self._writer.write(data)

    async def drain(self) -> None:
        await self._writer.drain()

    def close(self) -> None:
        if self._writer:
            try:
                self._writer.close()
            except Exception:
                pass

    @property
    def is_closing(self) -> bool:
        if self._writer:
            t = self._writer.transport
            return t is not None and t.is_closing()
        return False

    def _problem(self, text: str) -> None:
        """Log a connect problem once, not on every retry."""
        log.log(logging.DEBUG if text == self._last_problem else logging.WARNING, text)
        self._last_problem = text

    async def _handshake(self) -> bool:
        """Ping and wait for the app's hello/pong, keeping that line for the daemon."""

        async def wait_reply() -> bool:
            buf = b""
            while chunk := await self._reader.read(4096):
                buf += chunk
                # The CLI echoes our ping back (without a newline); the app
                # never sends one.  Let go of the port right away so qFlipper
                # and others can use it.
                if b'"ping"' in buf:
                    return False
                *lines, rest = buf.split(b"\n")
                for i, line in enumerate(lines):
                    msg = protocol.decode(line)
                    if msg and msg.get("t") in ("hello", "pong"):
                        self._pending = b"\n".join([*lines[i:], rest])
                        return True
            return False

        try:
            self._writer.write(protocol.ping_msg())
            await self._writer.drain()
            return await asyncio.wait_for(wait_reply(), config.USB_HANDSHAKE_TIMEOUT)
        except Exception as e:  # timeout, or the port vanished mid-handshake
            log.debug("USB: handshake failed: %r", e)
            return False

    @property
    def flipper_present(self) -> bool:
        """True if the port is certainly a Flipper (macOS names it flip_<name>)."""
        return "flip_" in (self._detect_port() or "")

    # ── Port detection ─────────────────────────────────────────────

    def _detect_port(self) -> str | None:
        if config.SERIAL_PORT:
            return config.SERIAL_PORT
        ports = sorted(glob.glob(config.SERIAL_GLOB_PATTERN))
        # Dual CDC: channel 0 = CLI, channel 1 = app (higher suffix)
        return ports[-1] if ports else None
