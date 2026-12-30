#!/usr/bin/env python3
"""What the Flipper shows: turns hook payloads into a short title and a body.

Imported by the Python hooks, and run as a command by hooks.json and the shell
hooks:  screen.py prompt|step|message|stop|stop-failure|ended|session-end|
        interrupt|task|start < payload
The bridge converts the text to what the Flipper's font can show and cuts it to
length, so nothing here needs to count characters precisely.
"""

import hashlib
import json
import os
import re
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _runtime import SKIP_STOP_FLAG, SOCKET_PATH  # noqa: E402

BODY_MAX = 400
DETAIL_MAX = 2000  # of an approval; the bridge is told the full length
STARTED = time.time()  # events are ordered by when their hook began


def send(action: str, text: str = "", subtext: str = "", **extra) -> dict:
    """Send to the bridge; never raises."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect(SOCKET_PATH)
            msg = {"action": action, "text": text, "subtext": subtext[:BODY_MAX], "at": STARTED, **extra}
            s.sendall(json.dumps(msg).encode())
            s.shutdown(socket.SHUT_WR)
            return json.loads(s.recv(4096).decode() or "{}")
    except (OSError, ValueError):
        return {}


def read_payload() -> dict:
    try:
        data = json.loads(sys.stdin.read())
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


# ── Text ─────────────────────────────────────────────────────────

def plain(text: object) -> str:
    """Markdown and markup → one line of readable text."""
    t = str(text or "")
    t = re.sub(r"<(system-reminder|local-command-\w+|command-\w+)>.*?</\1>", " ", t, flags=re.S)
    t = re.sub(r"```.*?(```|$)", " ", t, flags=re.S)
    t = re.sub(r"^\s*\|.*\|\s*$", " ", t, flags=re.M)               # tables
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)                 # links
    t = re.sub(r"\*\*|`", "", t)
    # Headings and list items end up on one line, so they need punctuation.
    t = re.sub(r"^\s*#{1,6}\s+(.*?)[\s:.]*$", r"\1:", t, flags=re.M)
    t = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+(.*?[^\s.,;:!?])\s*$", r"\1;", t, flags=re.M)
    t = re.sub(r"^\s*(>|[-*+]|\d+[.)])\s+", "", t, flags=re.M)
    return " ".join(t.split()).rstrip(";")


def paragraphs(text: str) -> list[str]:
    return [p for p in (plain(p) for p in re.split(r"\n\s*\n", re.sub(r"```.*?(```|$)", "", text, flags=re.S))) if p]


def sentences(paras: list[str]) -> str:
    return " ".join(p if p[-1] in ".,:;!?)" else p + "." for p in paras)


def short_path(path: object) -> str:
    """The folder and the file name say enough: bridge/daemon.py"""
    return "/".join(str(path or "").rstrip("/").split("/")[-2:])


def first(data: dict, *keys: str) -> str:
    for k in keys:
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            return plain(v)
    return ""


# ── Events ───────────────────────────────────────────────────────

def plan_step(data: dict) -> tuple[str, str] | None:
    """The step in progress of a to-do list or plan."""
    items = data.get("todos") or data.get("items")
    if not isinstance(items, list):
        return None
    steps = [i for i in items if isinstance(i, dict) and i.get("content")]
    for n, i in enumerate(steps, 1):
        if i.get("status") == "in_progress":
            return f"Step {n} of {len(steps)}", plain(i.get("activeForm") or i["content"])
    return None


def step(tool: str, data: dict) -> tuple[str, str] | None:
    """Title and body for a tool call, or None if it says nothing useful."""
    described = first(data, "description")
    if tool == "Bash":
        return "Running", described or first(data, "command")
    if tool in ("Read", "NotebookRead"):
        return "Reading", short_path(data.get("file_path") or data.get("notebook_path"))
    if tool in ("Edit", "MultiEdit", "NotebookEdit"):
        return "Editing", short_path(data.get("file_path") or data.get("notebook_path"))
    if tool == "Write":
        return "Writing", short_path(data.get("file_path"))
    if tool in ("Grep", "Glob"):
        where = short_path(data.get("path"))
        return "Searching files", first(data, "pattern") + (f" in {where}" if where else "")
    if tool == "WebSearch":
        return "Searching the web", first(data, "query")
    if tool == "WebFetch":
        return "Reading a page", re.sub(r"^https?://(www\.)?", "", first(data, "url"))
    if tool in ("Agent", "Task"):
        return "Subagent", described or first(data, "prompt")
    if tool == "Skill":
        return "Using a skill", first(data, "skill", "command")
    if tool == "AskUserQuestion":
        qs = [plain(q.get("question")) for q in data.get("questions") or [] if isinstance(q, dict)]
        return ("Claude asks", " ".join(qs)) if qs else None
    planned = plan_step(data)
    if planned:
        return planned
    if tool.startswith("mcp__"):
        name = re.sub(r"[_-]+", " ", tool.split("__")[-1]).strip()
        detail = first(data, "description", "title", "query", "command", "url", "name", "message", "text")
        # Without details, only the name of the tool would be left.
        return (name[:1].upper() + name[1:], detail) if detail else None
    return None


def call_key(data: dict) -> str:
    """The same for a tool call's approval request and its result."""
    call = [data.get("session_id"), data.get("tool_name"), data.get("tool_input")]
    return hashlib.sha256(json.dumps(call, sort_keys=True).encode()).hexdigest()


def permission(tool: str, data: dict, server: object = None) -> tuple[str, str, str]:
    """What is about to be allowed: a title, the exact command or target, and
    how Claude describes it.  server: the payload's mcp_server object."""
    if tool == "Bash":
        return "Run command", "$ " + str(data.get("command") or "").strip(), first(data, "description")
    if tool in ("Edit", "MultiEdit", "Write", "NotebookEdit", "Read"):
        return f"{tool} file", str(data.get("file_path") or data.get("notebook_path") or ""), ""
    if tool == "ExitPlanMode":
        return "Start this plan?", "", plain(data.get("plan"))
    if tool in ("WebFetch", "WebSearch"):
        return tool, str(data.get("url") or data.get("query") or ""), ""
    values = "; ".join(f"{k}: {v if isinstance(v, str) else json.dumps(v)}" for k, v in data.items())
    if not tool.startswith("mcp__"):
        return tool, values, ""
    # Several servers can offer a tool of the same name
    _, where, name = (tool.split("__", 2) + ["", ""])[:3]
    if isinstance(server, dict) and server.get("name"):
        where = str(server["name"])
    name = re.sub(r"[_-]+", " ", name or tool).strip()
    return name[:1].upper() + name[1:], f"on {where}\n{values}".strip(), ""


def failure(tool: str, data: dict, error: str) -> tuple[str, str]:
    lines = [plain(line) for line in error.splitlines()]
    reason = next((x for x in lines if x and not x.startswith("Exit code")), "")
    what = (step(tool, data) or (tool, ""))[1]
    return "Failed", ": ".join(p for p in (what, reason) if p) or tool


def agents_running(data: dict) -> bool:
    """At the end of a turn: whether subagents go on in the background."""
    tasks = data.get("background_tasks")
    return any(isinstance(t, dict) and t.get("type") in ("subagent", "teammate", "workflow")
               for t in (tasks if isinstance(tasks, list) else []))


def finished(message: str, background: object = None) -> tuple[str, str]:
    """The end of a turn: what Claude wants to know, or else what it said."""
    paras = paragraphs(message)
    title, body = "Done", sentences(paras)
    if paras and paras[-1].endswith("?"):
        question = re.split(r"(?<=[.!?:])\s+", paras[-1])[-1]
        title, body = "Claude asks", sentences([question, *paras[:-1]])
    elif isinstance(background, list) and background:
        title = "Still running"
        names = [plain(b.get("description")) for b in background if isinstance(b, dict) and b.get("description")]
        body = "; ".join(names) or body
    return title, body


def main() -> None:
    data = read_payload()
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    # Subagents work in parallel; showing all their steps would only flicker.
    if event in ("step", "message") and data.get("agent_id"):
        return
    session = str(data.get("session_id") or "")
    if event == "step":
        args = data.get("tool_input") or {}
        # The notify skill sets the screen itself.
        if os.path.basename(SOCKET_PATH) in str(args.get("command")):
            return
        tool = str(data.get("tool_name"))
        shown = step(tool, args)
        if shown and tool == "AskUserQuestion":  # waits for the user
            send("notify", *shown, sound="alert", vibro=True)
        elif shown:
            send("display", *shown, session=session)
    elif event == "message":
        text = plain(data.get("delta"))
        # Only its first lines, and not over a text sent by the notify skill
        if text and not data.get("index") and not os.path.exists(SKIP_STOP_FLAG):
            send("display", "Claude", text, session=session, message=True)
    elif event == "interrupt":
        send("notify", "Stopped", "Interrupted by you" if data.get("source") == "user" else "", sound="interrupt", vibro=True, ended=session)
    elif event == "task":
        send("notify", "Task done", first(data, "task_subject", "task_description"), sound="success", vibro=True)
    elif event == "prompt":
        prompt = plain(data.get("prompt"))
        send("display", "Working on" if prompt else "Working", prompt, session=session, prompt=True)
    elif event == "stop":
        if data.get("interrupted"):
            send("notify", "Interrupted", "", sound="interrupt", vibro=True, ended=session)
        else:
            title, body = finished(str(data.get("last_assistant_message") or ""), data.get("background_tasks"))
            send("notify", title, body, sound="success", vibro=True, ended=session, agents_running=agents_running(data))
    elif event == "stop-failure":
        send("notify", "API error", first(data, "last_assistant_message", "error"), sound="error", vibro=True, ended=session)
    elif event == "ended":  # without a text, because the notify skill has set the screen
        send("turn_ended", ended=session, agents_running=agents_running(data))
    elif event == "session-end":
        send("turn_ended", ended=session, gone=True)
    elif event == "start":
        how = {"startup": "New session", "resume": "Resumed", "clear": "Cleared", "compact": "Compacted"}
        what = how.get(str(data.get("source")), "Connected")
        project = os.path.basename(str(data.get("cwd") or "").rstrip("/"))
        send("notify", what, f"Project {project}" if project else "", sound="connect", vibro=True)


if __name__ == "__main__":
    main()
