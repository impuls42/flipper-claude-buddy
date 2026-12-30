"""What the Flipper shows, from the hook payload to the message it is sent."""
import asyncio, json, os, socket, subprocess, sys, tempfile, threading, time, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from bridge import config, protocol
from bridge.claude_ipc import ClaudeIPC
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
        asked = screen.permission("Bash", {"command": "rm -rf x", "description": "Tidy up"})
        self.assertEqual(sent(protocol.perm_msg(*asked)), {"tool": "Run command", "detail": "$ rm -rf x\n(Tidy up)"})

    def test_a_long_description_does_not_hide_the_command(self):
        asked = screen.permission("Bash", {"command": "rm -rf ~/work", "description": "Tidy up " * 60})
        detail = sent(protocol.perm_msg(*asked))["detail"]
        self.assertTrue(detail.startswith("$ rm -rf ~/work\n(Tidy up ")); self.assertLessEqual(len(detail), protocol.BODY_MAX)

    def test_permission_never_shows_a_different_command(self):
        for command, shown in (("rm -rf build\u5907\u4efd", "$ rm -rf build??"), ("rm -rf c\u0430che", "$ rm -rf c?che"),   # Cyrillic a
                               ("echo a\u200bb\u2014c", "$ echo a?b?c"), ("a\x1bb\r\nc\td", "$ a?b\nc?d"),
                               ('rm -rf "My  Files"', '$ rm -rf "My ?Files"'), ("a   b", "$ a ??b"),
                               ("if x:\n    y\n\nz", "$ if x:\n    y\n\nz")):
            with self.subTest(command=command):
                self.assertEqual(sent(protocol.perm_msg(*screen.permission("Bash", {"command": command})))["detail"], shown)

    def test_an_mcp_request_names_its_server(self):
        for server, where in (({"name": "Production storage", "source": "user"}, "Production storage"), (None, "prod")):
            asked = screen.permission("mcp__prod__delete_file", {"path": "/a"}, server)
            self.assertEqual(sent(protocol.perm_msg(*asked)), {"tool": "Delete file", "detail": f"on {where}\npath: /a"})
        self.assertEqual(screen.permission("mcp__x__ping", {})[:2], ("Ping", "on x"))

    def test_a_plan_is_prose(self):
        asked = screen.permission("ExitPlanMode", {"plan": "# \u041f\u043b\u0430\u043d\n1. One\n2. Two"})
        self.assertEqual(sent(protocol.perm_msg(*asked))["detail"], "Plan: One; Two")

    def test_a_cut_permission_says_so(self):
        detail = sent(protocol.perm_msg("Run command", "echo " + "a b " * 200))["detail"]
        self.assertRegex(detail, r"\.\.\. \[\+\d+ more\]$")
        self.assertLessEqual(len(detail), protocol.BODY_MAX)
        # The hook sends only the beginning of a very long one
        for part, length in (("x" * 2000, 20000), ("x" + " " * 1999, 20000)):
            detail = sent(protocol.perm_msg("Run command", part, "", length))["detail"]
            kept, more = detail.split("... [+"); self.assertGreaterEqual(int(more.split()[0]) + 2000, length)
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

    async def ask(self, **kw):
        """A request that the Flipper shows"""
        n = len(self.d.serial.lines)
        kw = {"tool": "Run command", "detail": "ls", "session": "A", "key": "call-1", "at": 5.0, "about": "List files", **kw}
        task = asyncio.create_task(self.do("permission_request", **kw))
        while len(self.d.serial.lines) == n and not task.done(): await asyncio.sleep(0)
        return task

    async def press(self, allow=True, **kw):
        await self.d._handle_flipper_msg({"t": "perm_resp", "d": {"allow": allow, "always": False, "esc": False, **kw}})

    def last(self): return self.d.serial.shown()[-1]
    def text(self): return [self.d.serial.lines[-1]["d"].get(k) for k in ("text", "sub")]
    NOTE = ["Approve on the Mac", "Run command: List files"]

    async def test_steps_do_not_cover_a_permission_request(self):
        task = await self.ask()
        self.assertEqual((await self.do("display", text="Running", at=1.0))["status"], "held")
        self.assertEqual(self.d.serial.shown(), [("perm", "Run command")])
        await self.press()
        self.assertTrue((await task)["allowed"]); self.assertEqual(self.last(), ("status", "Running"))

    async def test_other_texts_wait_until_the_question_is_answered(self):
        task = await self.ask()
        await self.do("notify", text="Done", subtext="Tests pass.", ended="B", sound="success", at=6.0)
        self.assertEqual(self.last(), ("notify", ""))            # heard, not shown
        await self.press(); self.assertTrue((await task)["allowed"])
        self.assertEqual(self.text(), ["Done", "Tests pass."])

    async def test_a_denied_command_is_not_shown_as_running(self):
        await self.do("display", text="Running", at=1.0)
        task = await self.ask(); await self.press(allow=False)
        self.assertFalse((await task)["allowed"])
        self.assertEqual(self.d.serial.lines[-1]["d"], {"line1": "Denied", "line2": "Run command: List files"})

    async def test_an_answer_counts_only_for_its_own_request(self):
        first = await self.ask(); old = self.d.serial.lines[-1]["d"]["id"]
        await self.do("tool_done", key="call-1"); await first
        second = await self.ask(key="call-2"); new = self.d.serial.lines[-1]["d"]["id"]
        self.assertNotEqual(old, new)
        await self.press(id=old); await asyncio.sleep(0.01); self.assertFalse(second.done())
        await self.press(id=new); self.assertTrue((await second)["allowed"])

    async def test_a_second_request_is_not_shown_as_running(self):
        first = await self.ask()
        await self.do("display", text="Running", subtext="Deploy", session="B", at=5.5)
        second = await self.ask(session="B", key="call-2", about="Deploy", at=5.6)
        self.assertEqual((await second)["status"], "busy")
        await self.press(); await first
        self.assertEqual(self.text(), ["Approve on the Mac", "Run command: Deploy"])
        await self.do("tool_done", key="call-2", sound="cmd")   # approved there
        self.assertEqual(self.last(), ("status", "Running"))

    async def test_answering_on_the_mac_clears_the_request(self):
        await self.do("display", text="Running", at=1.0)
        task = await self.ask()
        await self.do("tool_done", key="call-1", sound="cmd")
        self.assertEqual((await task)["status"], "ask"); self.assertEqual(self.last(), ("status", "Running"))

    async def test_an_answered_request_never_stays_on_the_screen(self):
        task = await self.ask(agent="s1")            # nothing to go back to
        await self.do("tool_done", key="call-1")     # a tool without a sound
        await task; self.assertEqual(self.last(), ("status", "Working"))

    async def test_what_shows_that_a_request_was_answered(self):
        main, sub = {}, {"agent": "s1"}
        for what, asked, event, settled in (
            ("another tool", main, dict(action="tool_done", key="call-2", sound="cmd"), False),
            ("a sound", main, dict(action="notify", sound="alert"), False),
            ("new prompt", main, dict(action="display", text="Working on", session="A", prompt=True, at=6.0), True),
            ("prompt elsewhere", main, dict(action="display", text="Working on", session="B", prompt=True, at=6.0), False),
            ("Claude goes on", main, dict(action="display", text="Claude", session="A", message=True, at=9.0), True),
            ("its text before the request", main, dict(action="display", text="Claude", session="A", message=True, at=5.2), False),
            ("a step", main, dict(action="display", text="Running", session="A", at=6.0), False),
            ("end of the turn", main, dict(action="notify", text="Done", ended="A", at=9.0), True),
            ("end of another turn", main, dict(action="notify", text="Done", ended="B", at=9.0), False),
            ("end of the session", main, dict(action="turn_ended", ended="A", gone=True), True),
            ("the subagent stops", sub, dict(action="notify", text="Subagent done", session="A", agent="s1", at=9.0), True),
            ("another subagent stops", sub, dict(action="notify", text="Subagent done", session="A", agent="s2", at=9.0), False),
            ("Claude goes on beside a subagent", sub, dict(action="display", text="Claude", session="A", message=True, at=9.0), False),
            ("the turn ends with the subagent", sub, dict(action="notify", text="Done", ended="A", at=9.0), True),
            ("the subagent outlives the turn", sub, dict(action="notify", text="Done", ended="A", agents_running=True, at=9.0), False),
        ):
            with self.subTest(what):
                self.setUp(); task = await self.ask(**asked); await self.do(**event); await asyncio.sleep(0.01)
                self.assertEqual(task.done(), settled)
                if settled:
                    self.assertEqual(self.last()[1], event.get("text", "Working")); self.assertEqual(self.d._left, [])
                else:
                    self.assertIn(self.last()[0:2], (("perm", "Run command"), ("notify", "")))
                    await self.press(); await task

    async def test_a_background_subagent_that_asks_after_the_turn(self):
        await self.do("notify", text="Done", ended="A", agents_running=True, at=1.0)
        task = await self.ask(agent="s1")
        await self.do("notify", text="Subagent done", session="A", agent="s1", at=9.0)
        await task; self.assertEqual(self.text()[0], "Done")     # not the subagent's text

    async def left_alone(self, **kw):
        real = asyncio.wait_for
        with mock.patch("bridge.daemon.asyncio.wait_for", lambda f, timeout: real(f, 0.05)):
            task = await self.ask(**kw)
            return task

    async def test_an_unanswered_request_is_left_to_the_mac(self):
        await self.do("display", text="Running", at=1.0)
        self.assertEqual((await (await self.left_alone()))["status"], "timeout")
        self.assertEqual(self.text(), self.NOTE); self.assertEqual(self.d.serial.lines[-1]["d"]["sound"], "alert")
        await self.do("tool_done", key="call-1", sound="cmd")    # approved there
        self.assertEqual(self.last(), ("status", "Running")); self.assertEqual(self.d._left, [])

    async def test_no_note_for_a_request_that_was_denied_on_the_mac(self):
        # The subagent that asked stops, and then the turn: nothing waits any more
        await self.do("display", text="Subagent", session="A", at=1.0)
        await (await self.left_alone(agent="s1")); self.assertEqual(self.text(), self.NOTE)
        await self.do("notify", text="Done", ended="A", at=9.0); self.assertEqual(self.text()[0], "Done")
        await self.do("tool_done", key="other", sound="cmd"); self.assertEqual(self.d._left, [])
        # Claude goes on to another tool without a word
        task = await self.left_alone(session="B", key="call-2", at=10.0)
        await self.do("display", text="Reading", session="B", at=13.0); await task
        self.assertEqual(self.last(), ("status", "Reading"))

    async def test_a_restarted_app_shows_what_waits(self):
        task = await self.ask()
        with mock.patch.object(self.d, "_load_commands", return_value=[]), mock.patch.object(self.d.serial, "is_own_flipper", False, create=True):
            await self.d._handle_flipper_msg({"t": "hello", "d": {}})
        self.assertEqual((await task)["status"], "no_flipper"); self.assertEqual(self.text(), self.NOTE)

    async def test_a_turn_that_ends_without_a_text_is_over_too(self):
        await self.do("display", text="Working on", session="A", at=1.0)
        await self.do("notify", text="Build failed")        # the notify skill
        await self.do("turn_ended", ended="A")
        await self.do("display", text="Claude", session="A", message=True, at=2.0)
        self.assertEqual(self.d.serial.shown()[-1], ("notify", "Build failed"))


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
                    got.append(json.loads(data)); c.sendall(b'{"status": "ask"}'); c.close()
            t = threading.Thread(target=serve); t.start()
            hook = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"][event][0]["hooks"][0]
            env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(PLUGIN), "FLIPPER_BRIDGE_RUNTIME_DIR": rt, "PYTHONDONTWRITEBYTECODE": "1"}
            env.pop("FLIPPER_BRIDGE_SOCKET", None)
            out = subprocess.run(["/bin/bash", "-c", hook["command"]], input=json.dumps(payload), text=True, env=env, capture_output=True)
            end = time.time() + 10   # some hooks leave the sending to the background
            while len(got) < messages and time.time() < end: time.sleep(0.05)
            time.sleep(0.5); done.set(); t.join(); srv.close()
            self.assertEqual((out.returncode, out.stderr), (0, ""), event)
            self.got = got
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
            ("PostToolUse", {"tool_name": "mcp__a__b", "tool_input": {}}, [("", "")]),
            ("PostToolUseFailure", {**bash, "error": "Exit code 2\nno rule"}, [("Failed", "Build it: no rule")]),
            ("Stop", {"last_assistant_message": "It builds."}, [("Done", "It builds.")]),
            ("StopFailure", {"error": "rate_limit", "last_assistant_message": "API Error: Rate limit reached"}, [("API error", "API Error: Rate limit reached")]),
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

    def test_a_tool_result_matches_its_request(self):
        call = {"session_id": "A", "tool_name": "Bash", "tool_input": {"command": "x" * 30000, "description": "Long"}}
        self.run_hook("PermissionRequest", call, 1); asked = self.got[0]
        self.assertEqual((asked["length"], len(asked["detail"]), asked["session"], asked["agent"]), (30002, 2000, "A", ""))
        for event in ("PostToolUse", "PostToolUseFailure"):
            self.run_hook(event, call, 1); self.assertEqual(self.got[0]["key"], asked["key"])

    def test_the_end_of_a_turn_is_always_reported(self):
        for event in ("Stop", "StopFailure", "Interrupt"):
            self.run_hook(event, {"session_id": "A"}, 1); self.assertEqual(self.got[0]["ended"], "A")
        real = tempfile.TemporaryDirectory
        def with_flag(**kw):
            d = real(**kw); Path(d.name, "claude-flipper-skip-stop.flag").touch(); return d
        with mock.patch("tempfile.TemporaryDirectory", with_flag):
            self.run_hook("Stop", {"session_id": "A"}, 1)
        self.assertEqual((self.got[0]["action"], self.got[0]["ended"]), ("turn_ended", "A"))
        for tasks, running in (([], False), ([{"type": "shell"}], False), ([{"type": "subagent"}], True)):
            self.run_hook("Stop", {"session_id": "A", "background_tasks": tasks}, 1); self.assertEqual(self.got[0]["agents_running"], running)
        self.run_hook("SessionEnd", {"session_id": "A", "reason": "clear"}, 1); self.assertTrue(self.got[0]["gone"])

    def test_a_subagent_is_recognised(self):
        who = {"session_id": "A", "agent_id": "s1", "agent_type": "Explore"}
        self.run_hook("PermissionRequest", {**who, "tool_name": "mcp__a__b", "tool_input": {}, "mcp_server": {"name": "Files"}}, 1)
        self.assertEqual((self.got[0]["agent"], self.got[0]["detail"]), ("s1", "on Files"))
        self.run_hook("SubagentStop", who, 1); self.assertEqual(self.got[0]["agent"], "s1")

    def test_a_question_is_not_offered_as_yes_or_no(self):
        shown, out = self.run_hook("PermissionRequest", {"tool_name": "AskUserQuestion", "tool_input": {"questions": []}})
        self.assertEqual((shown, out), ([], ""))


class Socket(unittest.IsolatedAsyncioTestCase):
    async def test_requests_of_any_size_and_client(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as d, mock.patch.object(config, "SOCKET_PATH", d + "/s"):
            got = []; ipc = ClaudeIPC()
            async def action(request): got.append(request); return {"status": "ok"}
            ipc.on_action(action); await ipc.start()
            try:
                for size, half_close in ((10, True), (10, False), (200_000, True), (200_000, False)):   # nc does not half-close
                    r, w = await asyncio.open_unix_connection(d + "/s")
                    data = json.dumps({"detail": "\u0436" * size}, ensure_ascii=False).encode()
                    for i in range(0, len(data), 7001): w.write(data[i:i + 7001]); await w.drain(); await asyncio.sleep(0)
                    if half_close: w.write_eof()
                    self.assertEqual(json.loads(await asyncio.wait_for(r.read(), 3)), {"status": "ok"}); w.close()
                    self.assertEqual(len(got.pop()["detail"]), size)
            finally:
                await ipc.stop()


if __name__ == "__main__":
    unittest.main()
