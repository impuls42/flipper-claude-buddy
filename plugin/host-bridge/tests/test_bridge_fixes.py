"""Run from plugin/host-bridge:  python -m unittest discover tests"""
import asyncio, json, os, pty, re, socket, stat, subprocess, sys, tempfile, threading, tty, types, unittest
from pathlib import Path
from unittest import mock

from bridge import config, daemon as daemon_mod, input as input_mod, transport_bt
from bridge.claude_ipc import ClaudeIPC
from bridge.transport_auto import AutoTransport
from bridge.transport_usb import UsbTransport

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


class FakePort:
    """A pty that behaves like the firmware CLI (echo) or like the app (hello)."""

    def __init__(self, app: bool, stuck: bool = False):
        self.master, slave = pty.openpty()
        tty.setraw(self.master); tty.setraw(slave)
        self.path, self.slave, self.app = os.ttyname(slave), slave, app
        self.reading = threading.Event()
        if stuck:  # fill the port's buffer, so that the next write to it fails
            os.set_blocking(slave, False)
            try:
                while os.write(slave, b"x" * 512): pass
            except BlockingIOError:
                pass
        else:
            self.reading.set()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        self.reading.wait()
        try:
            while data := os.read(self.master, 4096):
                if not self.app:
                    os.write(self.master, b"Welcome to Flipper Zero\r\n\r\n>: " + data.rstrip(b"\n"))
                elif b'"ping"' in data:
                    os.write(self.master, b'{"v":1,"t":"hello","d":{"fw":"t","bt":"Pixelo"}}\n{"v":1,"t":"po')
                    os.write(self.master, b'ng","d":{}}\n')
        except OSError:
            pass


def fake_bleak(devices):
    """bleak stand-in: scanner runs the real filter over (name, local_name, address, uuids)."""
    seen = {}

    class Scanner:
        @staticmethod
        async def find_device_by_filter(f, timeout):
            seen["scanned"] = True
            for name, local, addr, uuids in devices:
                d = types.SimpleNamespace(name=name, address=addr)
                if f(d, types.SimpleNamespace(local_name=local, service_uuids=uuids)):
                    seen["match"] = addr
                    return None
            return None

    return types.SimpleNamespace(BleakScanner=Scanner, BleakClient=None), seen


UUID = config.FLIPPER_ADV_UUID


class Usb(unittest.IsolatedAsyncioTestCase):
    async def test_cli_is_not_taken_for_the_app(self):
        with mock.patch.object(config, "SERIAL_PORT", FakePort(app=False).path):
            t0 = asyncio.get_running_loop().time()
            self.assertFalse(await UsbTransport().connect())
            self.assertLess(asyncio.get_running_loop().time() - t0, 1)  # lets go early

    async def test_app_connects_and_hello_is_kept(self):
        with mock.patch.object(config, "SERIAL_PORT", FakePort(app=True).path):
            t = UsbTransport()
            self.assertTrue(await t.connect())
            self.assertEqual(json.loads(await t.readline())["d"]["bt"], "Pixelo")
            self.assertEqual(json.loads(await t.readline())["t"], "pong")  # split across reads
            t.close()

    async def test_auto_stays_off_ble_while_flipper_is_on_the_cable(self):
        t = AutoTransport()
        t._helper.available = mock.AsyncMock(return_value=False)  # may be running for real
        t._usb.connect = mock.AsyncMock(return_value=False)
        t._bt.connect = mock.AsyncMock(return_value=True)
        t._usb._detect_port = lambda: "/dev/cu.usbmodemflip_Pixelo1"
        self.assertFalse(await t.connect()); t._bt.connect.assert_not_called()
        t._usb._detect_port = lambda: None
        self.assertTrue(await t.connect()); t._bt.connect.assert_called_once()


class Ble(unittest.IsolatedAsyncioTestCase):
    async def scan(self, devices, name="Flipper", address="", blocked=""):
        mod, seen = fake_bleak(devices)
        with mock.patch.dict(sys.modules, bleak=mod), mock.patch.object(config, "BT_DEVICE_NAME", name), \
             mock.patch.object(config, "BT_ADDRESS", address), \
             mock.patch.object(transport_bt, "_macos_bluetooth_blocked", return_value=blocked):
            self.assertFalse(await transport_bt.BtTransport().connect())
        return seen

    async def test_known_name_ignores_other_flippers(self):
        others = [("Flipper Zorblat", "Flipper Zorblat", "Z", [UUID]), ("Claude Flipper", None, "D", [])]
        for wanted in ("Pixelo", "Flipper Pixelo", "pixelo"):
            self.assertNotIn("match", await self.scan(others, wanted))
            for shown in (("Flipper Pixelo", None), ("flip_Pixelo", None), ("stale", "Flipper Pixelo")):
                self.assertEqual((await self.scan(others + [(*shown, "MINE", [])], wanted))["match"], "MINE")

    async def test_generic_name_keeps_old_behaviour(self):
        self.assertEqual((await self.scan([("x", None, "Z", [UUID])]))["match"], "Z")

    async def test_address_pin_wins(self):
        devs = [("Flipper Pixelo", None, "FAKE", [UUID]), ("?", None, "AA:BB", [])]
        self.assertEqual((await self.scan(devs, "Pixelo", "aa:bb"))["match"], "AA:BB")

    async def test_rejected_flippers_are_named_in_the_log(self):
        with self.assertLogs("bridge.transport_bt", "WARNING") as logs:
            await self.scan([("Flipper Zorblat", None, "Z", ["00003081-0000-1000-8000-00805f9b34fb"]), ("TV", None, "T", [])], "Pix")
        text = "\n".join(logs.output)
        self.assertIn("ignored Flipper Zorblat, because only 'Pix'", text); self.assertNotIn("TV", text)

    async def link(self, behaviour, t=None):
        """Connect to a Flipper that answers ("app"), stays silent ("stock") or drops the link."""
        device = types.SimpleNamespace(name="Flipper Pixelo", address="A"); clients = []

        class Client:
            def __init__(self, d, disconnected_callback):
                self.dropped, self.is_connected = disconnected_callback, True
                self.services = types.SimpleNamespace(get_characteristic=lambda u: types.SimpleNamespace(properties=[]))
                clients.append(self)
            async def connect(self): pass
            async def start_notify(self, uuid, cb): self.cb = cb
            async def disconnect(self): self.is_connected = False; self.dropped(self)
            async def write_gatt_char(self, uuid, data, response):
                if behaviour == "app":
                    self.cb(0, bytearray(b'{"v":1,"t":"hel')); self.cb(0, bytearray(b'lo","d":{}}\n'))
                elif behaviour == "stock":
                    self.cb(0, bytearray(b"\xff\x00\n"))
                else:
                    self.is_connected = False; self.dropped(self)

        scanner = types.SimpleNamespace(find_device_by_filter=mock.AsyncMock(return_value=device))
        t = t or transport_bt.BtTransport()
        with mock.patch.dict(sys.modules, bleak=types.SimpleNamespace(BleakScanner=scanner, BleakClient=Client)), \
             mock.patch.object(transport_bt, "_macos_bluetooth_blocked", return_value=""), \
             mock.patch.object(config, "BT_PAIRING_TIMEOUT", 0.2), mock.patch.object(config, "BT_ANSWER_TIMEOUT", 0.2):
            ok = await t.connect()
        return t, ok, clients

    async def test_only_an_answering_app_counts_as_connected(self):
        t, ok, clients = await self.link("app")
        self.assertTrue(ok); self.assertEqual(json.loads(await t.readline())["t"], "hello")
        t, ok, clients = await self.link("stock")
        self.assertFalse(ok); self.assertFalse(clients[0].is_connected)
        _, ok, clients = await self.link("app", t)                   # leaves the Flipper to others for a while
        self.assertFalse(ok); self.assertEqual(clients, [])

    async def test_a_dropped_link_is_retried_once_at_once(self):
        t, ok, clients = await self.link("drop"); self.assertFalse(ok)
        t, ok, clients = await self.link("drop", t); self.assertEqual(len(clients), 1)
        _, ok, clients = await self.link("app", t); self.assertEqual(clients, [])

    async def test_name_is_learned_only_from_the_users_own_flipper(self):
        with tempfile.TemporaryDirectory() as d:
            for own in (False, True):
                cache = f"{d}/{own}"
                with mock.patch.object(config, "BT_NAME_CACHE", cache), mock.patch.object(daemon_mod, "_save_bt_name_to_plugin_config") as save:
                    dm = daemon_mod.Daemon(mock.Mock(is_own_flipper=own, types_itself=False), mock.Mock(), mock.Mock())
                    dm._load_commands = lambda: []
                    await dm._handle_flipper_msg({"t": "hello", "d": {"bt": "Zorblat"}})
                    self.assertEqual((os.path.exists(cache), save.called), (own, own))
        self.assertTrue(UsbTransport.is_own_flipper); self.assertFalse(transport_bt.BtTransport.is_own_flipper)

    async def test_blocked_bluetooth_is_never_touched(self):
        self.assertEqual(await self.scan([("Flipper Pixelo", None, "M", [UUID])], "Pixelo", blocked="no"), {})

    def test_macos_guard(self):
        def run(status, term={}, may_prompt=None):
            m = types.SimpleNamespace(CBManager=types.SimpleNamespace(authorization=lambda: status))
            env = {k: "" for k in transport_bt._TERMINAL_VARS} | term
            with mock.patch.dict(sys.modules, CoreBluetooth=m), mock.patch.object(sys, "platform", "darwin"), \
                 mock.patch.object(transport_bt, "_responsible_app_may_prompt", return_value=may_prompt), \
                 mock.patch.dict(os.environ, env):
                return bool(transport_bt._macos_bluetooth_blocked())
        iterm = {"TERM_PROGRAM": "iTerm.app"}
        self.assertEqual([run(3), run(0), run(0, iterm), run(2, iterm)], [False, True, False, True])
        self.assertFalse(run(0, {"ALACRITTY_WINDOW_ID": "1"}))       # sets no TERM_PROGRAM
        self.assertFalse(run(0, may_prompt=True))                    # the app itself decides, if known
        self.assertTrue(run(0, iterm, may_prompt=False))


class Submit(unittest.IsolatedAsyncioTestCase):
    """OK and "yes" without Flipper Bridge.app, as set on the Flipper."""

    async def calls(self, kind, platform, **data):
        own = mock.Mock(**{f: mock.AsyncMock() for f in ("send_keystroke", "send_text", "send_chars", "send_modified_keystroke")})
        dm = daemon_mod.Daemon(mock.Mock(types_itself=False), mock.Mock(), own)
        with mock.patch.object(sys, "platform", platform):
            await dm._handle_flipper_msg({"t": kind, "d": data})
        return [(c[0], *c[1]) for c in own.method_calls if c[0].startswith("send")]

    async def test_plain_enter_is_the_default(self):
        self.assertEqual(await self.calls("enter", "darwin"), [("send_keystroke", "return")])
        self.assertEqual(await self.calls("yes", "darwin"), [("send_text", "yes", "")])

    async def test_command_enter(self):
        cmd, ctrl = (("send_modified_keystroke", 36, m) for m in ("command down", "control down"))
        self.assertEqual(await self.calls("enter", "darwin", cmd=True), [cmd])
        self.assertEqual(await self.calls("yes", "darwin", cmd=True), [("send_text", "yes", "command down")])
        self.assertEqual(await self.calls("enter", "linux", cmd=True), [ctrl])

    async def test_text_and_command_enter_go_out_in_one_script(self):
        with mock.patch.object(input_mod, "_run_applescript", mock.AsyncMock()) as run:
            await input_mod.AppleScriptInputBackend().send_text("yes", "command down")
            await input_mod.AppleScriptInputBackend().send_text("yes")
        scripts = [c.args[0] for c in run.call_args_list]
        self.assertEqual(len(scripts), 2)
        self.assertIn('keystroke "yes"\n    key code 36 using {command down}\n', scripts[0])
        self.assertIn('keystroke "yes"\n    key code 36\n', scripts[1])
        with mock.patch.object(input_mod, "_run_xdotool", mock.AsyncMock()) as run:
            await input_mod.XdotoolInputBackend().send_text("yes", "control down")
        self.assertEqual(run.call_args_list[-1].args[0], ["key", "ctrl+Return"])


class Ipc(unittest.IsolatedAsyncioTestCase):
    async def test_private_socket_and_replacement_survives(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as d, mock.patch.object(config, "SOCKET_PATH", d + "/s"):
            old, new = ClaudeIPC(), ClaudeIPC()
            await old.start(); self.assertEqual(stat.S_IMODE(os.stat(d + "/s").st_mode), 0o600)
            await new.start(); await old.stop(); self.assertTrue(os.path.exists(d + "/s"))
            await new.stop(); self.assertFalse(os.path.exists(d + "/s"))


class Hooks(unittest.TestCase):
    def test_everyone_agrees_on_the_socket_path(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FLIPPER_", "XDG_"))}
        skill = (SCRIPTS.parent / "skills/notify/SKILL.md").read_text()
        block = re.search(r"```bash\n(DIR=.*?\nSOCK=.*?)\n", skill, re.S)[1]
        for tmp in ("/tmp", "/private/tmp/elsewhere"):
            run = lambda *c: subprocess.check_output(c, env={**env, "TMPDIR": tmp}, text=True, cwd=SCRIPTS).strip()
            paths = {run("bash", "-c", '. ./_runtime.sh; echo "$SOCKET"'), run("zsh", "-c", block + '\necho "$SOCK"'),
                     run(sys.executable, "-B", "-c", "import _runtime; print(_runtime.SOCKET_PATH)"),
                     run(sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {str(SCRIPTS.parent / 'host-bridge')!r}); from bridge import config; print(config.SOCKET_PATH)")}
            self.assertEqual(len(paths), 1, paths)

    @unittest.skipUnless(sys.platform == "darwin", "the app is for macOS")
    def test_app_socket_ignores_the_runtime_dir_override(self):
        env = {**os.environ, "FLIPPER_BRIDGE_RUNTIME_DIR": "/tmp/elsewhere"}
        run = lambda *c: subprocess.check_output(c, env=env, text=True, cwd=SCRIPTS).strip()
        want = run("getconf", "DARWIN_USER_TEMP_DIR") + "claude-flipper-helper.sock"
        self.assertEqual(run("bash", "-c", '. ./_runtime.sh; echo "$HELPER_SOCKET"'), want)
        self.assertEqual(run(sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {str(SCRIPTS.parent / 'host-bridge')!r}); from bridge import config; print(config.HELPER_SOCKET_PATH)"), want)

    @unittest.skipUnless(sys.platform == "darwin", "macOS ships the right nc")
    def test_shell_hooks_work_with_gnu_netcat_first_in_path(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as d:
            Path(d, "nc").write_text("#!/bin/sh\necho \"nc: invalid option -- U\" >&2; exit 1\n"); os.chmod(d + "/nc", 0o755)
            srv = socket.socket(socket.AF_UNIX); srv.bind(d + "/s"); srv.listen(); srv.settimeout(5)
            got = []
            def serve():
                c, _ = srv.accept(); got.append(json.loads(c.recv(4096))); c.sendall(b"{}"); c.close()
            t = threading.Thread(target=serve, daemon=True); t.start()
            env = {**os.environ, "PATH": d + ":" + os.environ["PATH"], "FLIPPER_BRIDGE_SOCKET": d + "/s", "FLIPPER_BRIDGE_RUNTIME_DIR": d}
            subprocess.run([SCRIPTS / "on-stop.sh"], input="{}", text=True, env=env, timeout=10, check=True)
            t.join(6); srv.close()
            self.assertEqual(got and got[0]["action"], "notify")

    def test_always_is_a_one_time_allow(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as d:
            srv = socket.socket(socket.AF_UNIX); srv.bind(d + "/s"); srv.listen()
            def serve():
                c, _ = srv.accept(); c.recv(4096); c.sendall(b'{"status":"ok","allowed":true,"always":true}'); c.close()
            threading.Thread(target=serve, daemon=True).start()
            req = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "permission_suggestions": [{"type": "addRules"}]}
            out = subprocess.run([sys.executable, "-B", SCRIPTS / "on-permission-request.py"], input=json.dumps(req), text=True,
                                 capture_output=True, env={**os.environ, "FLIPPER_BRIDGE_SOCKET": d + "/s"}, timeout=10)
            srv.close()
            self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["decision"], {"behavior": "allow"})


if __name__ == "__main__":
    unittest.main()
