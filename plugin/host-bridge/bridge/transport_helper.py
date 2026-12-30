"""Transport through "Flipper Bridge.app" (see mac-helper/).

The app owns the USB/Bluetooth link and types button presses into Claude
itself, so this process needs neither Bluetooth nor Accessibility permission.
"""

import asyncio
import logging
import os

from . import config, protocol
from .transport import Transport

log = logging.getLogger(__name__)


class HelperTransport(Transport):
    types_itself = True  # the daemon must not send keystrokes
    is_own_flipper = True  # its name is built into the app

    def __init__(self):
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def available(self) -> bool:
        """Connect to the app if it is running. Does not wait for the Flipper."""
        if not os.path.exists(config.HELPER_SOCKET_PATH):
            return False
        try:
            self._reader, self._writer = await asyncio.open_unix_connection(config.HELPER_SOCKET_PATH)
            return True
        except OSError as e:
            log.debug("Helper: not running: %s", e)
            return False

    async def connect(self) -> bool:
        if not await self.available():
            return False
        return await self.wait_for_flipper()

    async def wait_for_flipper(self) -> bool:
        """Block until the app has found the Flipper; False if the app goes away."""
        try:
            while line := await self._reader.readline():
                msg = protocol.decode(line)
                if msg and msg.get("t") == "link":
                    log.info("Helper: Flipper connected over %s", msg.get("d", {}).get("via"))
                    return True
        except (OSError, ValueError) as e:
            log.debug("Helper: %s", e)
        except asyncio.CancelledError:
            self.close()
            raise
        self.close()
        return False

    async def readline(self) -> bytes:
        return await self._reader.readline()

    async def write(self, data: bytes) -> None:
        self._writer.write(data)

    async def drain(self) -> None:
        await self._writer.drain()

    def close(self) -> None:
        if self._writer:
            self._writer.close()

    @property
    def is_closing(self) -> bool:
        return self._writer is None or self._writer.is_closing()
