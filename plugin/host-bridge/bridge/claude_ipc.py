"""Unix domain socket server for Claude Code hooks IPC.

Simple request/response: hooks connect, send a JSON action, get a response.
"""

import asyncio
import json
import logging
import os

from . import config

log = logging.getLogger(__name__)

MAX_REQUEST = 1024 * 1024


class ClaudeIPC:
    def __init__(self):
        self._server: asyncio.Server | None = None
        self._on_action = None
        self._socket_id = None  # (st_dev, st_ino) of the socket we created

    def on_action(self, callback):
        self._on_action = callback

    async def start(self):
        if os.path.exists(config.SOCKET_PATH):
            os.unlink(config.SOCKET_PATH)
        self._server = await asyncio.start_unix_server(
            self._handle_client, path=config.SOCKET_PATH
        )
        # Owner-only: the socket drives permission decisions and keystroke
        # targeting, so no other local user may write to it.
        os.chmod(config.SOCKET_PATH, 0o600)
        self._socket_id = self._stat_socket()
        log.info("IPC listening on %s", config.SOCKET_PATH)

    @staticmethod
    def _stat_socket():
        try:
            st = os.stat(config.SOCKET_PATH)
        except OSError:
            return None
        return st.st_dev, st.st_ino

    @staticmethod
    async def _read_request(reader: asyncio.StreamReader) -> dict | None:
        """A larger request arrives in pieces.  Not every client closes its side
        after sending (nc does not), so it ends where the JSON is complete."""
        data = b""
        while piece := await reader.read(65536):
            data += piece
            if len(data) > MAX_REQUEST:
                raise ValueError("request too large")
            try:
                return json.loads(data)
            except ValueError:
                pass
        return json.loads(data) if data.strip() else None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ):
        try:
            request = await asyncio.wait_for(self._read_request(reader), timeout=10.0)
            if request is None:
                return

            if self._on_action:
                response = await self._on_action(request)
            else:
                response = {"status": "ok"}

            writer.write(json.dumps(response).encode() + b"\n")
            await writer.drain()
        except asyncio.TimeoutError:
            log.warning("IPC: read timeout")
        except (ConnectionError, BrokenPipeError):
            log.debug("IPC: client disconnected")
        except Exception as e:
            log.error("IPC: error: %s", e)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def stop(self):
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        # A replacement bridge may already be listening on the same path.
        if self._socket_id and self._stat_socket() == self._socket_id:
            os.unlink(config.SOCKET_PATH)
