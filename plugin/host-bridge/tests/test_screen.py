"""What the Flipper shows, from the hook payload to the message it is sent."""
import asyncio, json, os, socket, subprocess, sys, tempfile, threading, time, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from bridge import protocol
from bridge.daemon import Daemon

PLUGIN = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PLUGIN / "scripts"))
import screen  # noqa: E402


def sent(line: bytes) -> dict:
    return json.loads(line)["d"]


class Texts(unittest.TestCase):
    def test_steps_say_what_happens(self):
        for tool, data, expected in (
            ("Bash", {"command": "cd x && make", "description": "Run every test"}, ("Running", "Run every test")),
            ("Bash", {"command": "make test"}, ("Running", "make test")),
            ("Edit", {"file_path": "/a/b/bridge/daemon.py"}, ("Editing", "bridge/daemon.py")),
            ("Grep", {"pattern": "foo", "path": "/x/src"}, ("Searching files", "foo in x/src")),
            ("TodoWrite", {"todos": [{"content": "A", "status": "completed"},
                                     {"content": "Build", "activeForm": "Building", "status": "in_progress"}]},
             ("Step 2 of 2", "Building")),
            ("AskUserQuestion", {"questions": [{"question": "Which one?"}]}, ("Claude asks", "Which one?")),
            ("ToolSearch", {"query": "x"}, None),
            ("mcp__app__advance", {"advance": True}, None),
        ):
            with self.subTest(tool=tool, data=data):
                self.assertEqual(screen.step(tool, data), expected)

    def test_end_of_a_turn_puts_the_question_first(self):
        self.assertEqual(screen.finished("**It works.**\n\n- one\n- two\n\nNothing is committed. Merge it?"),
                         ("Claude asks", "Merge it? It works. one; two."))
        self.assertEqual(screen.finished("All tests pass.\n\n```\ncode?\n```"), ("Done", "All tests pass."))
        self.assertEqual(screen.finished("", None), ("Done", ""))
        self.assertEqual(screen.finished("I will wait.", [{"description": "Build the app"}]), ("Still running", "Build the app"))

    def test_permission_shows_the_real_command(self):
        title, detail = screen.permission("Bash", {"command": "rm -rf x", "description": "Tidy up"})
        self.assertEqual((title, detail), ("Run command", "Tidy up\n$ rm -rf x"))
        self.assertEqual(sent(protocol.perm_msg(title, detail))["detail"], "Tidy up\n$ rm -rf x")

    def test_a_cut_permission_says_so(self):
        detail = sent(protocol.perm_msg("Run command", "echo " + "a b " * 200))["detail"]
        self.assertRegex(detail, r"\.\.\. \[\+\d+ more\]$")
        self.assertLessEqual(len(detail), protocol.BODY_MAX)

    def test_text_is_what_the_font_can_show(self):
        text = protocol.flipper_text("“Готово” — naïve → 🎉 done\tnow", 99)
        self.assertEqual(text, '"Hotovo" - naive -> done now')
        self.assertTrue(text.isascii())
        self.assertEqual(protocol.flipper_text("one two three four five", 20), "one two three...")


class FakeSerial:
    connected = True

    def __init__(self): self.lines = []
    async def send(self, line): self.lines.append(json.loads(line))
    def shown(self): return [(m["t"], *[m["d"].get(k) for k in ("line1", "text", "tool") if k in m["d"]]) for m in self.lines]


class Order(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.d = Daemon(mock.MagicMock(), mock.MagicMock(), mock.MagicMock()); self.d.serial = FakeSerial()

    async def do(self, action, **kw):
        return await self.d._handle_ipc_action({"action": action, **kw})

    async def test_a_late_hook_does_not_replace_newer_text(self):
        await self.do("display", text="Editing", at=2.0)
        self.assertEqual((await self.do("display", text="Reading", at=1.0))["status"], "outdated")
        await self.do("notify", sound="error", text="Failed", at=1.5)   # still heard
        self.assertEqual(self.d.serial.shown(), [("status", "Editing"), ("notify", "")])

    async def test_last_message_does_not_restart_a_finished_turn(self):
        await self.do("display", text="Working on", session="A", at=1.0)
        await self.do("notify", text="Done", ended="A", at=2.0)
        await self.do("display", text="Claude", session="A", message=True, at=2.1)
        self.assertEqual(self.d.serial.shown()[-1], ("notify", "Done"))
        await self.do("display", text="Working on", session="A", at=3.0)
        await self.do("display", text="Claude", session="A", message=True, at=3.1)
        self.assertEqual(self.d.serial.shown()[-1], ("status", "Claude"))

    async def test_a_subagent_does_not_cover_the_answer(self):
        await self.do("notify", text="Subagent done", session="A", at=1.0)
        await self.do("notify", text="Done", ended="A", at=2.0)
        await self.do("notify", text="Subagent done", session="A", at=3.0)
        self.assertEqual(self.d.serial.shown(), [("notify", "Subagent done"), ("notify", "Done")])

    async def ask(self):
        task = asyncio.create_task(self.do("permission_request", tool="Run command", detail="ls"))
        while not self.d._perm_future: await asyncio.sleep(0)
        return task

    async def test_steps_do_not_cover_a_permission_request(self):
        task = await self.ask()
        self.assertEqual((await self.do("display", text="Running", at=1.0))["status"], "held")
        self.assertEqual(self.d.serial.shown(), [("perm", "Run command")])
        self.d._perm_future.set_result({"allow": True, "always": False})
        self.assertTrue((await task)["allowed"])
        self.assertEqual(self.d.serial.shown()[-1], ("status", "Running"))

    async def test_answering_on_the_mac_clears_the_request(self):
        await self.do("display", text="Running", at=1.0)
        task = await self.ask()
        await self.do("notify", sound="cmd", vibro=False)   # the tool has run: sound only
        self.assertEqual((await task)["status"], "ask")
        self.assertEqual(self.d.serial.shown()[-1], ("status", "Running"))

    async def test_a_finished_turn_is_not_covered_after_a_request(self):
        await self.do("display", text="Running", at=1.0)
        task = await self.ask()
        await self.do("notify", text="Done", at=2.0)
        await task
        self.assertEqual(self.d.serial.shown()[-1], ("notify", "Done"))


class HookScripts(unittest.TestCase):
    """The commands in hooks.json against a stand-in for the bridge's socket."""

    def run_hook(self, event, payload, messages=0):
        with tempfile.TemporaryDirectory(dir="/tmp") as rt:
            got, srv = [], socket.socket(socket.AF_UNIX)
            srv.bind(rt + "/claude-flipper-bridge.sock"); srv.listen(); srv.settimeout(0.1); done = threading.Event()

            def serve():
                while not done.is_set():
                    try:
                        c, _ = srv.accept()
                    except TimeoutError:
                        continue
                    data = b""
                    while part := c.recv(65536): data += part
                    got.append(json.loads(data)); c.sendall(b"{}"); c.close()
            t = threading.Thread(target=serve); t.start()
            hook = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"][event][0]["hooks"][0]
            env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(PLUGIN), "FLIPPER_BRIDGE_RUNTIME_DIR": rt, "PYTHONDONTWRITEBYTECODE": "1"}
            env.pop("FLIPPER_BRIDGE_SOCKET", None)
            out = subprocess.run(["/bin/bash", "-c", hook["command"]], input=json.dumps(payload), text=True, env=env, capture_output=True)
            end = time.time() + 10   # some hooks leave the sending to the background
            while len(got) < messages and time.time() < end: time.sleep(0.05)
            time.sleep(0.5); done.set(); t.join(); srv.close()
            self.assertEqual((out.returncode, out.stderr), (0, ""), event)
            return [(m.get("text"), m.get("subtext")) for m in got], out.stdout

    def test_every_event(self):
        bash = {"tool_name": "Bash", "tool_input": {"command": "make", "description": "Build it"}}
        cases = (
            ("UserPromptSubmit", {"prompt": "Fix the \"bug\"\nplease"}, [("Working on", 'Fix the "bug" please')]),
            ("PreToolUse", bash, [("Running", "Build it")]),
            ("PreToolUse", {**bash, "agent_id": "x"}, []),
            ("MessageDisplay", {"delta": "I will **look**.", "index": 0}, [("Claude", "I will look.")]),
            ("MessageDisplay", {"delta": "More.", "index": 1}, []),
            ("PostToolUse", bash, [("", "")]),
            ("PostToolUseFailure", {**bash, "error": "Exit code 2\nno rule"}, [("Failed", "Build it: no rule")]),
            ("Stop", {"last_assistant_message": "It builds."}, [("Done", "It builds.")]),
            ("Interrupt", {"source": "user"}, [("Stopped", "Interrupted by you")]),
            ("Notification", {"notification_type": "idle_prompt", "message": "x"}, [("", "")]),
            ("Notification", {"notification_type": "auth_success", "message": "x"}, []),
            ("SubagentStop", {"agent_type": "Explore", "last_assistant_message": "Found 3 files."}, [("Subagent done", "Found 3 files.")]),
            ("SubagentStop", {"agent_type": "", "last_assistant_message": "run the tests"}, []),   # prompt suggestion
            ("TaskCompleted", {"task_subject": "Write docs"}, [("Task done", "Write docs")]),
            ("Elicitation", {"message": "Your name?"}, [("Input needed", "Your name?")]),
            ("PreCompact", {}, [("Compacting", "Summarizing the conversation so far")]),
        )
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda c: self.run_hook(c[0], {"session_id": "A", **c[1]}, len(c[2])), cases))
        for (event, payload, expected), (shown, out) in zip(cases, results):
            with self.subTest(event=event, payload=payload):
                self.assertEqual(shown, expected); self.assertEqual(out, "")

    def test_a_question_is_not_offered_as_yes_or_no(self):
        shown, out = self.run_hook("PermissionRequest", {"tool_name": "AskUserQuestion", "tool_input": {"questions": []}})
        self.assertEqual((shown, out), ([], ""))


if __name__ == "__main__":
    unittest.main()
