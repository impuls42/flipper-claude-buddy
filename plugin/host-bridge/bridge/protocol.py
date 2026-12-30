"""JSON protocol for Flipper <-> Host Bridge communication."""

import json
import re
import time
import unicodedata
import uuid

# What fits the Flipper's buffers (PROTOCOL_MAX_FIELD_LEN / PROTOCOL_MAX_BODY_LEN)
TITLE_MAX = 40
BODY_MAX = 300

# The Flipper's font has ASCII only
_ASCII = {
    "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
    "–": "-", "—": "-", "−": "-", "…": "...", "•": "-", "·": "-", "→": "->", "←": "<-", "⇒": "=>",
    "✓": "+", "✔": "+", "✅": "+", "✗": "x", "✘": "x", "❌": "x", "×": "x", "≤": "<=", "≥": ">=", "≠": "!=",
    "€": "EUR", "ß": "ss", "ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "æ": "ae", "đ": "d",
}
_CYRILLIC = dict(zip(
    "абвгґдеєжзиіїйклмнопрстуфхцчшщьюяыэъё",
    ("a b v h g d e ie zh z y i i i k l m n o p r s t u f kh ts ch sh shch _ iu ia y e _ e").replace("_", "").split(" "),
))


def exact_text(text: object) -> str:
    """For approvals: what the screen cannot show exactly becomes "?", never a
    look-alike and never nothing, so that the text cannot pass for a different
    command.  That includes tabs and repeated spaces, which look like one space.
    Line breaks and indentation stay."""
    lines = str(text or "").replace("\r\n", "\n").strip("\n").split("\n")
    shown = ("".join(ch if ch.isascii() and ch.isprintable() else "?" for ch in line) for line in lines)
    return "\n".join(re.sub(r"(?<=\S)  +", lambda m: " " + "?" * (len(m[0]) - 1), line) for line in shown)


def flipper_text(text: object, limit: int, keep_lines: bool = False) -> str:
    """Text as the Flipper can show it: ASCII, tidy, and cut at a word."""
    out = []
    for ch in str(text or ""):
        if ch.isascii():
            out.append(ch if ch.isprintable() or ch == "\n" else " ")
        elif ch in _ASCII:
            out.append(_ASCII[ch])
        elif ch.lower() in _CYRILLIC:
            latin = _CYRILLIC[ch.lower()]
            out.append(latin.capitalize() if ch.isupper() else latin)
        else:  # é → e; emoji and the like → nothing
            out.append(unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode())
    joined = "".join(out)
    if keep_lines:
        s = "\n".join(line for line in (" ".join(x.split()) for x in joined.split("\n")) if line)
    else:
        s = " ".join(joined.split())
    if len(s) <= limit:
        return s
    cut = s[:limit - 3]
    head = cut.rsplit(" ", 1)[0]
    return (head if len(head) >= limit * 2 // 3 else cut).rstrip(" ,;:-") + "..."

def make_id() -> str:
    return uuid.uuid4().hex[:8]


def encode(msg_type: str, data: dict | None = None) -> bytes:
    msg = {
        "v": 1,
        "t": msg_type,
        "d": data or {},
    }
    return json.dumps(msg, separators=(",", ":")).encode() + b"\n"


def decode(line: bytes) -> dict | None:
    line = line.strip()
    if not line:
        return None
    try:
        msg = json.loads(line)
        if isinstance(msg, dict) and "t" in msg:
            return msg
    except ValueError:  # not JSON, or not even text (stock firmware over BLE)
        pass
    return None


def notify_msg(sound: str, vibro: bool = True, text: str = "", subtext: str = "") -> bytes:
    d: dict = {"sound": sound, "vibro": vibro, "text": flipper_text(text, TITLE_MAX)}
    if subtext:
        d["sub"] = flipper_text(subtext, BODY_MAX)
    return encode("notify", d)


def state_msg(claude_connected: bool = False) -> bytes:
    return encode("state", {"claude": claude_connected})


def status_msg(line1: str, line2: str = "") -> bytes:
    d: dict = {"line1": flipper_text(line1, TITLE_MAX)}
    if line2:
        d["line2"] = flipper_text(line2, BODY_MAX)
    return encode("status", d)


def ping_msg(rssi: int | None = None) -> bytes:
    d: dict[str, int] = {}
    if rssi is not None:
        d["rssi"] = int(rssi)
    return encode("ping", d)


def menu_msg(items: list[str]) -> bytes:
    return encode("menu", {"items": "|".join(items)})


def cmdmap_msg(full_commands: dict[str, str]) -> bytes:
    """For Flipper Bridge.app only: labels the Flipper's menu cut off, in full."""
    return encode("cmdmap", full_commands)


def perm_msg(tool: str, detail: str = "", about: str = "", length: int = 0, id: str = "") -> bytes:
    """detail: the exact command or target.  about: Claude's own words on it, shown
    only after the detail and only if there is room.  length: of the whole detail,
    if the hook sent just its beginning.  id: comes back with the answer."""
    d: dict = {"tool": flipper_text(tool, TITLE_MAX)}
    shown = exact_text(detail)
    missing = max(0, length - len(detail))
    if missing or len(shown) > BODY_MAX:
        # Say so: approving something should not rest on a cut-off text.
        room = BODY_MAX - len("... [+ more]") - len(str(len(shown) + missing))
        cut = shown[:room]
        shown = f"{cut}... [+{missing + len(shown) - len(cut)} more]"
    elif about:
        room = BODY_MAX - len(shown) - 3
        if not shown:
            shown = flipper_text(about, BODY_MAX)
        elif room >= 20:
            shown += f"\n({flipper_text(about, room)})"
    if shown:
        d["detail"] = shown
    if id:
        d["id"] = id
    return encode("perm", d)
