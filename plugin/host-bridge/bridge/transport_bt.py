"""
Bluetooth BLE transport — uses bleak to talk to the Flipper Zero BLE serial service.

Connection flow:
  1. Scan for a BLE device advertising config.FLIPPER_ADV_UUID (0x3082), falling back
     to a name prefix match against config.BT_DEVICE_NAME ("Flipper")
  2. Connect and look for the Flipper's Serial-over-BLE GATT service
  3. Use the known serial characteristic for both notify (RX) and write (TX)
  4. Subscribe to notifications on the serial characteristic
  5. Incoming notifications are buffered; readline() returns complete lines

Flipper BLE Serial UUIDs (official and Momentum firmware):
  Adv UUID: 00003082-0000-1000-8000-00805f9b34fb  (advertised service, used for scan)
  TX char:  19ed82ae-ed21-4c9d-4145-228e61fe0000  (Flipper→host, notify)
  RX char:  19ed82ae-ed21-4c9d-4145-228e62fe0000  (host→Flipper, write)

Install dependency:  pip install bleak   (or: pip install ".[bt]")
"""

import asyncio
import ctypes
import logging
import os
import plistlib
import sys
from pathlib import Path

from . import config, protocol
from .transport import Transport

log = logging.getLogger(__name__)


FLIPPER_SERIAL_TX_UUID = "19ed82ae-ed21-4c9d-4145-228e61fe0000"  # Flipper→host (notify)
FLIPPER_SERIAL_RX_UUID = "19ed82ae-ed21-4c9d-4145-228e62fe0000"  # host→Flipper (write)


# Set by terminals, which can show the permission prompt.  Not all of them set
# TERM_PROGRAM (Alacritty does not).
_TERMINAL_VARS = ("TERM_PROGRAM", "ALACRITTY_WINDOW_ID", "ALACRITTY_SOCKET", "KITTY_WINDOW_ID",
                  "WEZTERM_PANE", "ITERM_SESSION_ID", "GHOSTTY_RESOURCES_DIR")


def _responsible_app_may_prompt() -> bool | None:
    """Can the app macOS holds responsible for this process ask for Bluetooth?

    That is the app the user started (a terminal, Claude, …), not Python.  It
    needs a usage description in its Info.plist; Apple's own Terminal does not.
    Returns None if this cannot be determined.
    """
    try:
        lib = ctypes.CDLL(None)
        pid = lib.responsibility_get_pid_responsible_for_pid(os.getpid())
        buf = ctypes.create_string_buffer(4096)
        if pid <= 0 or lib.proc_pidpath(pid, buf, len(buf)) <= 0:
            return None
        exe = Path(os.fsdecode(buf.value))
        if exe.is_relative_to("/System/Applications"):
            return True
        for parent in exe.parents:
            if parent.name == "Contents" and parent.parent.suffix == ".app":
                info = plistlib.loads((parent / "Info.plist").read_bytes())
                return "NSBluetoothAlwaysUsageDescription" in info
    except Exception as e:
        log.debug("BT: responsible app unknown: %r", e)
    return None


def _macos_bluetooth_blocked() -> str:
    """Return why macOS would refuse Bluetooth, or "" if it can be used.

    macOS kills (SIGABRT) a process that touches CoreBluetooth when the app
    responsible for it has no Bluetooth usage description, e.g. a bridge
    started by the Claude desktop app.  Asking for the authorization status is
    safe; anything beyond that is not.
    """
    if sys.platform != "darwin":
        return ""
    try:
        from CoreBluetooth import CBManager

        status = CBManager.authorization()
    except Exception as e:
        log.debug("BT: authorization check failed: %r", e)
        return ""
    if status == 3:  # allowedAlways
        return ""
    if status in (1, 2):  # restricted, denied
        return ("Bluetooth is turned off for this app in System Settings → "
                "Privacy & Security → Bluetooth. Use the USB cable.")
    may_prompt = _responsible_app_may_prompt()
    if may_prompt is None:
        may_prompt = any(os.environ.get(v) for v in _TERMINAL_VARS)
    if may_prompt:
        return ""
    return ("The app that started this bridge cannot ask macOS for Bluetooth access. "
            "Use the USB cable, or start Claude Code from a terminal (if that does not "
            "ask either, run the plugin's scripts/bt-authorize.py there once).")


class BtTransport(Transport):
    def __init__(self):
        self._client = None
        self._tx_uuid = FLIPPER_SERIAL_TX_UUID  # subscribe for notify
        self._rx_uuid = FLIPPER_SERIAL_RX_UUID  # write to
        self._rx_buf = bytearray()
        self._rx_event = asyncio.Event()
        self._closed = True
        self._blocked_logged = False
        self._answered = False       # Claude Buddy has answered over BLE before
        self._not_before = 0.0       # loop time of the next attempt
        self._dropped_before = False

    # ── Transport interface ────────────────────────────────────────

    async def connect(self) -> bool:
        try:
            from bleak import BleakScanner, BleakClient
        except ImportError:
            log.error("BT transport requires bleak:  pip install bleak")
            return False

        blocked = _macos_bluetooth_blocked()
        if blocked:
            if not self._blocked_logged:
                log.warning("BT: %s", blocked)
                self._blocked_logged = True
            return False

        if asyncio.get_running_loop().time() < self._not_before:
            return False

        adv_uuid = config.FLIPPER_ADV_UUID.lower()
        name_prefix = config.BT_DEVICE_NAME
        pinned = config.BT_ADDRESS.lower()
        wanted = config.bt_pet_name(name_prefix)

        others: set[str] = set()  # Flippers in range that are not the wanted one

        def _is_flipper(device, adv_data) -> bool:
            if pinned or wanted:
                names = [n for n in (adv_data.local_name, device.name) if n]
                if pinned:
                    match = str(device.address).lower() == pinned
                else:
                    match = any(config.bt_pet_name(n) == wanted for n in names)
                # 0x3080…0x3083, depending on the Flipper's color
                if not match and any(u.lower().startswith("0000308") for u in adv_data.service_uuids):
                    others.add(names[0] if names else str(device.address))
                return match
            # Primary: 0xFEAF is broadcast in every Flipper advertisement packet.
            if adv_uuid in [u.lower() for u in adv_data.service_uuids]:
                return True
            # Fallback: name prefix, for OS-level ad caches that strip service UUIDs.
            return bool(name_prefix and device.name and device.name.startswith(name_prefix))

        timeout = config.BT_SCAN_TIMEOUT
        if pinned or wanted:
            log.info("BT: scanning for %s only (timeout %.0fs)…", pinned or repr(name_prefix), timeout)
        else:
            log.warning(
                "BT: no Flipper name known yet, will connect to the first Flipper in range "
                "(timeout %.0fs). Connect once over USB or set FLIPPER_BT_NAME.", timeout,
            )
        device = await BleakScanner.find_device_by_filter(
            _is_flipper,
            timeout=timeout,
        )
        if device is None:
            log.warning("BT: Flipper not found — is Bluetooth enabled and advertising?")
            if others:
                log.warning(
                    "BT: ignored %s, because only %s is accepted. If one of them is yours, connect "
                    "it once over USB or set its full name as bluetoothName / FLIPPER_BT_NAME.",
                    ", ".join(sorted(others)), pinned or repr(name_prefix),
                )
            return False

        log.info("BT: found %s (%s)", device.name, device.address)
        self._client = BleakClient(device, disconnected_callback=self._on_disconnect)
        try:
            await self._client.connect()
        except Exception as e:
            log.error("BT: connect to %s failed: %s", device.name, e)
            self._client = None
            return False

        # Verify the serial characteristics exist
        try:
            tx_char = self._client.services.get_characteristic(self._tx_uuid)
            rx_char = self._client.services.get_characteristic(self._rx_uuid)
        except Exception:
            tx_char = rx_char = None
        if tx_char is None or rx_char is None:
            log.error(
                "BT: serial characteristics not found on %s — "
                "is the Flipper running a compatible app?",
                device.name,
            )
            await self._client.disconnect()
            self._client = None
            return False

        log.info("BT: serial service found  TX=%s  RX=%s", self._tx_uuid, self._rx_uuid)
        log.info("BT: RX char properties: %s", rx_char.properties)
        mtu = getattr(self._client, "mtu_size", 23)
        log.info("BT: negotiated MTU=%d  (write chunk=%d)", mtu, max(1, min(mtu - 3, config.BT_WRITE_CHUNK)))

        self._closed = False
        self._rx_buf.clear()
        try:
            await self._client.start_notify(self._tx_uuid, self._on_notify)
        except Exception as e:
            log.error("BT: enabling notifications on %s failed: %s", device.name, e)
            await self._client.disconnect()
            self._client = None
            return False

        if not await self._wait_for_answer():
            # Claude Buddy restarts the Flipper's Bluetooth when it opens, so a
            # drop is worth one immediate retry.  Otherwise it is closed.
            dropped = self._closed
            if not dropped or self._dropped_before:
                self._not_before = asyncio.get_running_loop().time() + config.BT_UNANSWERED_PAUSE
            self._dropped_before = dropped
            log.info("BT: no answer from Claude Buddy on %s — is it open?", device.name)
            await self.aclose()
            return False

        self._answered = True
        self._dropped_before = False
        log.info("BT: connected to %s", device.name)
        return True

    async def _wait_for_answer(self) -> bool:
        """Ping until the app says hello/pong, which stays in the buffer."""
        first_time = sys.platform == "darwin" and not self._answered
        timeout = config.BT_PAIRING_TIMEOUT if first_time else config.BT_ANSWER_TIMEOUT

        async def wait() -> bool:
            ping_at = 0.0
            loop = asyncio.get_running_loop()
            while not self._closed:
                self._rx_event.clear()
                for line in bytes(self._rx_buf).split(b"\n")[:-1]:
                    msg = protocol.decode(line)
                    if msg and msg.get("t") in ("hello", "pong"):
                        return True
                if loop.time() >= ping_at:
                    await self.write(protocol.ping_msg())
                    ping_at = loop.time() + 2
                try:
                    await asyncio.wait_for(self._rx_event.wait(), max(0.05, ping_at - loop.time()))
                except asyncio.TimeoutError:
                    pass
            return False

        try:
            return await asyncio.wait_for(wait(), timeout)
        except asyncio.TimeoutError:
            return False
        except asyncio.CancelledError:  # shutting down: do not leave the link behind
            await self.aclose()
            raise
        except Exception as e:  # the link went away under a write
            log.debug("BT: no answer: %r", e)
            return False

    async def readline(self) -> bytes:
        """Block until a complete \\n-terminated line arrives via BLE notify."""
        while True:
            if b"\n" in self._rx_buf:
                idx = self._rx_buf.index(b"\n")
                line = bytes(self._rx_buf[: idx + 1])
                del self._rx_buf[: idx + 1]
                return line
            if self._closed:
                return b""
            self._rx_event.clear()
            # Re-check after clear to avoid losing a notification that arrived
            # between the buffer check above and clearing the event.
            if b"\n" in self._rx_buf or self._closed:
                continue
            await self._rx_event.wait()

    async def write(self, data: bytes) -> None:
        """Write to the RX characteristic in MTU-safe chunks.

        Uses write-without-response (Write Command) so the ATT layer does not
        add a second ACK on top of the serial profile's own credit system.
        Chunk size is derived from the negotiated ATT MTU (CoreBluetooth
        negotiates this automatically; MTU minus 3 bytes overhead).
        """
        mtu = getattr(self._client, "mtu_size", 23)
        chunk = max(1, min(mtu - 3, config.BT_WRITE_CHUNK))
        for i in range(0, len(data), chunk):
            await self._client.write_gatt_char(
                self._rx_uuid, data[i : i + chunk], response=False
            )

    async def drain(self) -> None:
        pass  # BLE writes are already awaited

    async def get_rssi(self) -> int | None:
        if not self._client or not self._client.is_connected:
            return None

        backend = getattr(self._client, "_backend", None)
        if backend is None or not hasattr(backend, "get_rssi"):
            return None

        try:
            return int(await backend.get_rssi())
        except Exception as e:
            log.debug("BT: RSSI read failed: %s", e)
            return None

    def close(self) -> None:
        self._closed = True
        self._rx_event.set()  # unblock any waiting readline()
        if self._client:
            asyncio.ensure_future(self._client.disconnect())

    async def aclose(self) -> None:
        """Disconnect BLE and wait for the peer to see it.

        The bridge is restarted every time the user exits and re-enters a
        Claude session.  If we just drop the process without awaiting the
        GATT disconnect, the Flipper's BLE stack has to wait for the
        supervision timeout before it notices and resumes advertising —
        during which the next bridge process can't find it.  Awaiting the
        disconnect here makes handover near-instant.
        """
        self._closed = True
        self._rx_event.set()
        client = self._client
        self._client = None
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception as e:
            log.warning("BT: disconnect error: %s", e)

    @property
    def is_closing(self) -> bool:
        if self._closed:
            return True
        return self._client is None or not self._client.is_connected

    # ── BLE callbacks ──────────────────────────────────────────────

    def _on_notify(self, _handle, data: bytearray) -> None:
        self._rx_buf.extend(data)
        self._rx_event.set()

    def _on_disconnect(self, _client) -> None:
        log.warning("BT: disconnected")
        self._closed = True
        self._rx_event.set()
