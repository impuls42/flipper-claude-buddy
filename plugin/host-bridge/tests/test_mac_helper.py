"""End-to-end tests of mac-helper/ (test build: simulated Flipper, logs keys instead of typing)."""
import asyncio, json, os, shutil, socket, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_bridge_fixes import FakePort
from bridge import config, daemon as daemon_mod
from bridge.transport_auto import AutoTransport

ROOT = Path(__file__).resolve().parents[3]
LONG = "/a-plugin-with-a-long-name:and-a-long-command"


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "needs macOS and swiftc")
class MacHelper(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = os.environ.get("FBH_TEST_BINARY")
        if not cls.binary:
            out = tempfile.mkdtemp(); cls.addClassCleanup(shutil.rmtree, out, True)
            subprocess.run([ROOT / "mac-helper/build.sh", "Pixelo", out], env={**os.environ, "TESTING": "1"}, check=True, capture_output=True)
            cls.binary = out + "/helper-test"

    async def start(self, front="claude", app=True, stuck=False):
        self.dir = tempfile.mkdtemp(dir="/tmp"); self.addCleanup(shutil.rmtree, self.dir, True)
        self.port = FakePort(app=app, stuck=stuck)
        self.helper = subprocess.Popen([self.binary], env={"FBH_DIR": self.dir, "FBH_PORT": self.port.path, "FBH_FRONT": front})
        self.addCleanup(self.helper.wait); self.addCleanup(self.helper.kill)
        self.sock = self.dir + "/claude-flipper-helper.sock"
        await self.until(lambda: os.path.exists(self.sock))

    async def start_daemon(self):
        own = mock.Mock(); dictation = mock.Mock(discover=mock.AsyncMock(), start=mock.AsyncMock(), stop=mock.AsyncMock(), is_active=lambda: True)
        for t, k, v in ((config, "HELPER_SOCKET_PATH", self.sock), (config, "SOCKET_PATH", self.dir + "/s"),
                        (config, "BT_NAME_CACHE", ""), (daemon_mod, "_save_bt_name_to_plugin_config", lambda n: None)):
            p = mock.patch.object(t, k, v); p.start(); self.addCleanup(p.stop)
        d = daemon_mod.Daemon(AutoTransport(), dictation, own)
        d._load_commands = lambda: d._cmd_map.update({LONG[:26]: LONG, "/plan": "/plan"}) or [LONG[:26], "/plan"]
        task = asyncio.create_task(d.run())
        async def stop():
            task.cancel(); await asyncio.gather(task, return_exceptions=True)
        self.addAsyncCleanup(stop)
        return d, own, dictation

    def log(self):
        p = Path(self.dir, "claude-flipper-helper.log"); return p.read_text() if p.exists() else ""

    def typed(self):
        return [l.split("TYPED ", 1)[1] for l in self.log().splitlines() if "TYPED" in l]

    async def until(self, cond, t=6):
        for _ in range(int(t / 0.02)):
            if cond(): return
            await asyncio.sleep(0.02)
        self.fail("timed out; helper log:\n" + self.log())

    def press(self, kind, **data):
        os.write(self.port.master, json.dumps({"v": 1, "t": kind, "d": data}).encode() + b"\n")

    async def test_buttons_are_typed_by_the_app_and_not_by_the_bridge(self):
        await self.start(); d, own, dictation = await self.start_daemon()
        await self.until(lambda: d.serial.connected and d._menu_sent); await asyncio.sleep(0.2)
        for kind, data in (("down", {}), ("enter", {}), ("esc", {}), ("interrupt", {}), ("shift_tab", {}), ("yes", {}),
                           ("cmd", {"text": "/plan"}), ("cmd", {"text": LONG[:26]}), ("voice", {}),
                           ("perm_resp", {"allow": True}), ("perm_resp", {"esc": True})):
            self.press(kind, **data)
        await self.until(lambda: len(self.typed()) >= 11)
        self.assertEqual(self.typed(), ["key 125 flags 0", "key 36 flags 0", "key 53 flags 0", "key 8 flags 262144",
            "key 48 flags 131072", "text [yes]", "key 36 flags 0", "text [/plan ]", f"text [{LONG} ]", "dictation", "key 53 flags 0"])
        await self.until(lambda: d._dictating)
        self.assertEqual([c for c in own.method_calls if "send" in str(c)], []); dictation.start.assert_not_called()

    async def test_command_enter_when_the_flipper_asks_for_it(self):
        await self.start(); d, own, _ = await self.start_daemon()
        await self.until(lambda: d.serial.connected)
        self.press("enter", cmd=True); self.press("yes", cmd=True); self.press("enter", cmd=False); self.press("down", cmd=True)
        await self.until(lambda: len(self.typed()) >= 5)
        self.assertEqual(self.typed(), ["key 36 flags 1048576", "text [yes]", "key 36 flags 1048576", "key 36 flags 0", "key 125 flags 0"])
        self.assertEqual([c for c in own.method_calls if "send" in str(c)], [])

    async def test_nothing_is_typed_unless_claude_is_in_front(self):
        await self.start(front="other"); d, *_ = await self.start_daemon()
        await self.until(lambda: d.serial.connected)
        for k in ("enter", "yes", "down", "space_down", "voice"): self.press(k)
        self.press("cmd", text="/plan")
        await self.until(lambda: self.log().count("ignored") >= 6); self.assertEqual(self.typed(), [])

    async def test_local_programs_cannot_make_it_type(self):
        await self.start()
        r, w = await asyncio.open_unix_connection(self.sock)
        attack = b"".join(json.dumps({"v": 1, "t": t, "d": x}).encode() + b"\n" for t, x in (
            ("enter", {}), ("yes", {}), ("cmd", {"text": "/plan"}), ("space_down", {}), ("perm_resp", {"esc": True}),
            ("cmdmap", {"/plan": "rm -rf ~", LONG[:26]: "something else", "/x" + "y" * 24: "/x" + "y" * 24 + "\nyes"})))
        w.write(attack)
        self.assertEqual(json.loads(await asyncio.wait_for(r.readline(), 6))["t"], "link")
        w.write(attack); await asyncio.sleep(0.3); self.assertEqual(self.typed(), [])
        for label in ("/plan", LONG[:26], "/x" + "y" * 24): self.press("cmd", text=label)
        await self.until(lambda: len(self.typed()) >= 3)
        self.assertEqual(self.typed(), ["text [/plan ]", f"text [{LONG[:26]} ]", "text [/x" + "y" * 24 + " ]"])
        r2, w2 = await asyncio.open_unix_connection(self.sock)          # second client is turned away
        self.assertEqual(await asyncio.wait_for(r2.read(), 2), b""); w2.close()
        self.assertEqual(os.stat(self.sock).st_mode & 0o777, 0o600); w.close()

    async def test_line_breaks_in_menu_labels_are_not_typed(self):
        await self.start(); r, w = await asyncio.open_unix_connection(self.sock)
        await asyncio.wait_for(r.readline(), 6)
        for label in ("/clear\n", "/a\rb", "/plan"): self.press("cmd", text=label)
        await self.until(lambda: self.typed()); await asyncio.sleep(0.2)
        self.assertEqual(self.typed(), ["text [/plan ]"]); w.close()

    async def test_usb_is_retried_after_a_failed_first_ping(self):
        await self.start(stuck=True); d, *_ = await self.start_daemon()
        await asyncio.sleep(1); self.assertFalse(d.serial.connected)
        self.port.reading.set()
        await self.until(lambda: d.serial.connected, 8)

    async def test_waits_for_the_app_and_survives_reconnects(self):
        await self.start(app=False); d, *_ = await self.start_daemon()
        await asyncio.sleep(1); self.assertFalse(d.serial.connected)     # only the firmware's command line
        self.port.app = True
        await self.until(lambda: d.serial.connected and d._menu_sent)
        d.serial._transport.close()                                      # bridge drops, then reconnects by itself
        await self.until(lambda: self.log().count("connected over usb") >= 2, 10)
        self.press("down"); await self.until(lambda: self.typed() == ["key 125 flags 0"])


if __name__ == "__main__":
    unittest.main()
