"""The real session hooks with a stand-in for the bridge process."""
import glob, hashlib, json, os, shutil, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2]
LEGACY = "/tmp/claude-flipper-bridge"
STUB = """#!/bin/bash
ls "$FLIPPER_BRIDGE_RUNTIME_DIR/claude-flipper-bridge.sessions" > "$FLIPPER_BRIDGE_RUNTIME_DIR/seen-at-start" 2>&1
sleep 0.4
exec "{python}" -c '
import os, signal, socket, sys, time
p = os.environ["FLIPPER_BRIDGE_RUNTIME_DIR"] + "/claude-flipper-bridge.sock"
s = socket.socket(socket.AF_UNIX); s.bind(p); s.listen(); ino = os.stat(p).st_ino
def stop(*a):
    time.sleep(0.5)  # closing the link takes a moment
    if os.path.exists(p) and os.stat(p).st_ino == ino: os.unlink(p)
    os._exit(0)
signal.signal(signal.SIGTERM, stop)
while True:
    c, _ = s.accept(); c.recv(65536); c.sendall(b"{{}}"); c.close()
' -m bridge
"""


class SessionHooks(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir="/tmp")); self.addCleanup(shutil.rmtree, self.dir, True)
        self.rt = self.dir / "rt"; home = self.dir / "home"; data = self.dir / "data"
        for d in (self.rt, home, data / "venv/bin"): d.mkdir(parents=True)
        stub = data / "venv/bin/python"; stub.write_text(STUB.format(python=sys.executable)); stub.chmod(0o755)
        hb = PLUGIN / "host-bridge"
        files = [hb / "pyproject.toml", *sorted(hb.glob("bridge/*.py"))]
        (data / "venv/.installed-hash").write_text(hashlib.md5(b"".join(f.read_bytes() for f in files)).hexdigest())
        # HOME has no Flipper Bridge.app, so a real one is left alone
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("FLIPPER_")}, "HOME": str(home),
                    "CLAUDE_PLUGIN_ROOT": str(PLUGIN), "CLAUDE_PLUGIN_DATA": str(data), "FLIPPER_BRIDGE_RUNTIME_DIR": str(self.rt)}
        self.addCleanup(lambda: self.pid() and os.kill(self.pid(), signal.SIGKILL))

    def hook(self, name, sid, **payload):
        p = subprocess.Popen([PLUGIN / f"scripts/on-{name}.sh"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=self.env, cwd=self.dir)
        p.stdin.write(json.dumps({"session_id": sid, **payload}).encode()); p.stdin.close()
        return p

    def run_hook(self, *a, **k):
        self.assertEqual(self.hook(*a, **k).wait(20), 0)

    def pid(self):
        try:
            pid = int((self.rt / "claude-flipper-bridge.pid").read_text()); os.kill(pid, 0); return pid
        except (OSError, ValueError):
            return None

    def usable(self):
        return self.pid() and (self.rt / "claude-flipper-bridge.sock").exists()

    def marker(self, sid):
        return self.rt / "claude-flipper-bridge.sessions" / sid

    def test_session_is_marked_before_the_bridge_starts(self):
        self.run_hook("session-start", "A"); self.assertIn("A", (self.rt / "seen-at-start").read_text().split())

    def test_overlapping_sessions_never_end_up_without_a_bridge(self):
        for delay in (0, 0.2, 0.5, 0.8, 1.1):
            with self.subTest(delay=delay):
                self.run_hook("session-start", "A"); end = self.hook("session-end", "A", reason="other")
                time.sleep(delay); start = self.hook("session-start", "B"); start.wait(20); end.wait(20); time.sleep(0.7)
                self.assertTrue(self.usable())
                self.run_hook("session-end", "B", reason="other"); time.sleep(0.8); self.assertFalse(self.usable())

    def test_prompts_keep_a_long_session_alive(self):
        self.run_hook("session-start", "A"); old = time.time() - 8 * 86400
        os.utime(self.marker("A"), (old, old)); self.run_hook("prompt-submit", "A")
        self.run_hook("session-start", "B"); self.run_hook("session-end", "B", reason="other"); time.sleep(0.8)
        self.assertTrue(self.marker("A").exists()); self.assertTrue(self.usable())

    def test_bridge_of_an_older_version_is_stopped(self):
        if glob.glob(LEGACY + ".pid"): self.skipTest("a real old bridge is recorded in /tmp")
        def record(*argv):
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", *argv]); self.addCleanup(p.wait); self.addCleanup(p.kill)
            Path(LEGACY + ".pid").write_text(str(p.pid)); self.addCleanup(Path(LEGACY + ".pid").unlink, True); return p
        old = record("-m", "bridge"); self.run_hook("session-start", "A")
        self.assertIsNotNone(old.wait(5)); self.assertFalse(os.path.exists(LEGACY + ".pid"))
        other = record("-m", "something-else"); self.run_hook("session-start", "B")   # a reused pid
        self.assertIsNone(other.poll()); self.assertFalse(os.path.exists(LEGACY + ".pid"))


if __name__ == "__main__":
    unittest.main()
