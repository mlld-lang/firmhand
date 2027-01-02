"""Shared display, model-list and draft helpers. Session launch belongs to host.driver."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shlex
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich import box
from rich._loop import loop_first
from rich.console import COLOR_SYSTEMS, Console, Group
from rich.containers import Lines
from rich.markdown import (
    CodeBlock,
    Heading,
    HorizontalRule,
    ListItem,
    Markdown,
    TableElement,
)
from rich.padding import Padding
from rich.segment import Segment
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from firmhand import attachments, connections, export, inputs, meter, session, style, tui
from firmhand.runtime import auth, providers
from firmhand.runtime.agent import plan_signs

if TYPE_CHECKING:
    from firmhand.host.stream import StreamingClient

EFFORTS = ("low", "medium", "high", "xhigh", "max")      # offered for a model whose levels are not known
# the commands as /help groups them; the `/` menu lists them in this order
COMMAND_GROUPS = [
    ("Conversation", {
        "/diff": "file changes since your last message (/diff all: since the first; /diff PATH: one file)",
        "/undo": "put the files back as they were before your last message",
        "/copy": "copy the model's last reply (/copy 2: the one before it; /copy code: a code block in it)",
        "/fork": "copy this conversation into a new session and go on there (also /branch)",
        "/context": "open the model's editable transcript in $EDITOR",
        "/thinking": "show the model's reasoning summaries (full) or leave them out",
        "/export": "save this session as a web page (or Markdown: /export notes.md)",
    }),
    ("Session", {
        "/new": "start a new session in this directory",
        "/resume": "switch to an earlier session (ctrl+a: every folder's; ctrl+r renames, ctrl+d deletes)",
        "/rename": "give this session a title",
        "/status": "model, credentials, context and cost of this session",
        "/quit": "leave (Ctrl-D also works)",
    }),
    ("Model", {
        "/model": "switch the model",
        "/effort": "reasoning effort, among those the model takes",
        "/usage": "this session's tokens and cost (and your ChatGPT plan's page)",
    }),
    ("Setup", {
        "/login": "sign in with ChatGPT, or save an OpenAI or Anthropic API key",
        "/logout": "remove the ChatGPT sign-in or a saved API key",
        "/mcp": "your MCP servers and their tools",
        "/skills": "the skills a new session here is told about",
        "/theme": "dark or light colours, or auto (the terminal's)",
        "/vim": "vim keys in the input, or back to the usual ones",
        "/mouse": "turn mouse capture off (the terminal selects) or back on (wheel scrolls, drag copies)",
        "/help": "commands and keys",
    }),
]
COMMANDS = {name: about for _, group in COMMAND_GROUPS for name, about in group.items()}
# the words other coding agents use for these, so that habit does not end in "no command"; not in the menu
ALIASES = {"/exit": "/quit", "/clear": "/new", "/branch": "/fork"}
# the thread: a turn hangs off one vertical line; each step is a branch, the turn's receipt closes it
DOT, PIPE, BRANCH, CLOSE = "●", " │", " ├─ ", " ╰─ "
ELBOW = INDENT = " │    "                              # tool output and diffs, under the thread
FRAMES = tui.SPIN
FAILED_LINES, FAILED_SHOWN = 8, 3                      # of a failed command's output; failed commands per run
TAIL_LINES = 4                                         # of a running command's output, under the activity line
WAIT_NOTE_S = 5.0                                      # seconds without a byte back before "Waiting for …"
IRREGULAR = {
    "being": "was", "beginning": "began", "breaking": "broke", "bringing": "brought", "building": "built",
    "buying": "bought", "catching": "caught", "choosing": "chose", "coming": "came", "cutting": "cut",
    "dealing": "dealt", "digging": "dug", "doing": "did", "drawing": "drew", "feeling": "felt", "finding": "found",
    "getting": "got", "giving": "gave", "going": "went", "having": "had", "hitting": "hit", "holding": "held",
    "keeping": "kept", "knowing": "knew", "laying": "laid", "leading": "led", "leaving": "left", "letting": "let",
    "losing": "lost", "making": "made", "meaning": "meant", "meeting": "met", "paying": "paid", "putting": "put",
    "reading": "read", "running": "ran", "saying": "said", "seeing": "saw", "seeking": "sought", "selling": "sold",
    "sending": "sent", "setting": "set", "shooting": "shot", "showing": "showed", "sitting": "sat",
    "speaking": "spoke", "spending": "spent", "splitting": "split", "standing": "stood", "sticking": "stuck",
    "taking": "took", "teaching": "taught", "telling": "told", "thinking": "thought", "understanding": "understood",
    "winning": "won", "writing": "wrote",
}
NOT_VERBS = {"anything", "billing", "ceiling", "evening", "everything", "morning", "nothing", "pricing", "something",
             "spring", "string", "thing", "things"}


def compaction_note(data: dict[str, Any]) -> str:
    if data.get("error"):
        return "Context compaction skipped: " + str(data["error"])
    head = "Context nearly full, compacted as a fallback" if data.get("fallback") else "Context compacted"
    return (f"{head}: {int(data.get('tokens_before') or 0):,} → "
            f"~{int(data.get('estimated_tokens_after') or 0):,} tokens; original transcript archived")


def past_tense(title: str) -> str:
    """"Clarifying the task" -> "Clarified the task": a reasoning step's title once the step is over. Only a leading
    -ing word changes (and one joined to it by "and" or "or"); anything else is left as it is."""
    words = title.split(" ")

    def past(word: str) -> str | None:
        low = word.lower()
        if not low.endswith("ing") or len(low) < 5 or not low.isalpha() or low in NOT_VERBS:
            return None
        for prefix in ("", "re", "un", "over", "out", "mis", "under"):
            if low.startswith(prefix) and low[len(prefix):] in IRREGULAR:
                done = prefix + IRREGULAR[low[len(prefix):]]
                break
        else:
            stem = low[:-3]
            done = (stem[:-1] + "ied" if stem.endswith("y") and stem[-2:-1] not in "aeiou" else
                    stem + "d" if stem.endswith("e") else stem + "ed")
        return done.capitalize() if word[0].isupper() else done

    first = past(words[0]) if words else None
    if first is None:
        return title
    words[0] = first
    for i in range(1, len(words) - 1):
        if words[i] in ("and", "or") and (joined := past(words[i + 1])):
            words[i + 1] = joined
    return " ".join(words)


def size_text(n: int) -> str:
    """A file's size as people read it: "512 bytes", "12 KB", "3.4 MB" (an image under a kilobyte read "0 KB")."""
    return f"{n} bytes" if n < 1024 else f"{n // 1024} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def kfmt(n: float) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}K" if n >= 1e3 else f"{int(n)}"


def edit_note(data: dict[str, Any]) -> str:
    """What a context edit did, in tokens: "48.2K → ≈9.6K tokens (-80%)"; in items when no request has reported
    usage yet."""
    t0, t1 = int(data.get("tokens_before") or 0), data.get("tokens_after_est")
    if t0 and t1 is not None:
        note = f"{kfmt(t0)} → ≈{kfmt(t1)} tokens ({100 * (t1 - t0) / t0:+.0f}%)"
    else:
        note = f"{data['before']} → {data['after']} items"
    images = int(data.get("images_after") or 0) - int(data.get("images_before") or 0)
    if images:
        note += f" · {images:+d} image{'s' if abs(images) != 1 else ''}"
    return note


def viewed_note(viewed: list[dict[str, Any]]) -> str:
    """The images a model put into its context to view them: "2 images · 1400×954, 1400×954"."""
    sizes = [f"{v['w']}×{v['h']}" if v.get("w") else f"{v.get('kb', 0)} KB" for v in viewed]
    shown = ", ".join(sizes[:3]) + (f", +{len(sizes) - 3}" if len(sizes) > 3 else "")
    return f"{len(viewed)} image{'s' if len(viewed) != 1 else ''} · {shown}"


def cost_text(agent: StreamingClient, long: bool = True) -> str:
    return session_cost(agent.meta, long)


def session_cost(m: dict[str, Any], long: bool = True) -> str:
    if not m.get("cost_known", True) or not m.get("input_tokens"):
        return ""
    if m.get("auth") == "chatgpt":
        return f"≈${m['cost_usd']:.2f}" + (" at API prices" if long else "")
    return f"${m['cost_usd']:.2f}"


def usage_text(m: dict[str, Any]) -> str:
    cached = f" ({100 * m['cached_tokens'] / m['input_tokens']:.0f}% cached)" if m["input_tokens"] else ""
    price = session_cost(m)
    calls = m["model_calls"]
    return (f"This session: {calls} model call{'s' * (calls != 1)} · in {m['input_tokens']:,}{cached} · "
            f"out {m['output_tokens']:,}" + (f" · {price}" if price else ""))


def status_text(agent: StreamingClient) -> str:
    m, cfg = agent.meta, agent.cfg
    cached = f" ({100 * m['cached_tokens'] / m['input_tokens']:.0f}% cached)" if m["input_tokens"] else ""
    cost = f" · {cost_text(agent)}" if cost_text(agent) else ""
    window = cfg.get("context_window")
    used = (f"{kfmt(m['last_context_tokens'])}/{kfmt(window)} ({100 * m['last_context_tokens'] / window:.0f}%)"
            if window else kfmt(m["last_context_tokens"]))
    return (f"{cfg['model']} · {cfg.get('reasoning_effort')} · context {used} · "
            f"session in {kfmt(m['input_tokens'])}{cached} out {kfmt(m['output_tokens'])}{cost}")


def context_share(agent: StreamingClient) -> float | None:
    """The share of the context window the last request used, or None before the first one."""
    window, used = agent.cfg.get("context_window"), agent.meta.get("last_context_tokens") or 0
    return min(1.0, used / window) if window and used else None


def footer_cost(m: dict[str, Any]) -> str:
    return session_cost(m, long=False) if m.get("cost_usd", 0) >= 0.01 else ""


def footer_parts(agent: StreamingClient) -> tuple[str, str]:
    """The footer around its context bar: model and effort before it, cost after."""
    cfg = agent.cfg
    return f"{cfg.get('model')} · {cfg.get('reasoning_effort')}", footer_cost(agent.meta)


def key_text(env: str) -> str:
    """The key a session signs with, named as /status lists the credentials: "NAME saved" or "NAME in the
    environment" ("" for none)."""
    return f"{env} in the environment" if env and os.environ.get(env) else f"{env} saved" if \
        env and providers.api_key(env) else ""


PLAN_SERVICES = ("ChatGPT plan", "GitHub Copilot")      # subscriptions: paid by the month, not by the token


def service_text(cfg: dict[str, Any], kind: str = "") -> str:
    """The service a session's requests go to, in a few words for the sidebar: whose plan or key is being used.
    *kind* is the credential its last call was signed with, when it has made one."""
    provider = str(cfg.get("provider") or "openai-responses")
    base = str(cfg.get("api_base") or "").rstrip("/")
    try:
        own = str(getattr(providers.get(provider), "api_base", "") or "").rstrip("/")
    except Exception:  # noqa: BLE001  a provider this version does not know
        own = ""
    if provider == providers.COPILOT:
        return "GitHub Copilot"
    if base and own and base != own:
        # a server of the person's own is one service whichever API it is spoken to in: a gateway that serves GPT
        # and Claude is not three
        return urlparse_host(base)
    if provider == "anthropic":
        return "Anthropic API"
    if provider == "openai-chat":
        for spec in session.SERVICES.values():
            if spec["provider"] == provider and str(spec.get("api_base") or "").rstrip("/") == base:
                return f"{spec['label']} API"
        return urlparse_host(base) if base else "No service set"
    if kind == "chatgpt" or (not kind and plan_signs(cfg)):
        return "ChatGPT plan"
    return "OpenAI API"


NAME_A_KEY = "--api-key-env names one"     # ends what plan_text says of another address that is sent no key


def plan_text(agent: StreamingClient) -> str:
    """How this session signs its requests: which credential, and the service when it is not the provider's own
    (a gateway). Its words match /status's list of credentials, so the two never seem to disagree."""
    provider = str(agent.cfg.get("provider") or "openai-responses")
    env = str(agent.cfg.get("api_key_env") or "")
    base = str(agent.cfg.get("api_base") or "").rstrip("/")
    own = str(getattr(providers.get(provider), "api_base", "") or "").rstrip("/")
    via = f" via {urlparse_host(base)}" if base and own and base != own else ""
    # The provider's own key is not sent to another address, so "set OPENAI_API_KEY" would not help there.
    unnamed = f"no API key{via}: {NAME_A_KEY}" if via and not env else ""
    if provider == "anthropic":
        key = key_text(env)
        return (f"Anthropic API{via} · {key}" if key else f"Anthropic API · {unnamed}" if unnamed
                else "Anthropic API · no key: firmhand login anthropic")
    if provider == providers.COPILOT:
        return "Using GitHub Copilot subscription (official SDK)"
    if provider == "openai-chat":
        return f"{agent.cfg.get('api_base') or 'set api_base'} · {key_text(env) or 'no API key'}"
    kind = agent.meta.get("auth") or ""
    if kind == "chatgpt" or (not kind and plan_signs(agent.cfg)):
        return f"Using ChatGPT plan · Manage usage: {auth.USAGE_URL}"
    if key_text(env):
        return f"Using {key_text(env)}{via}"
    if kind == "api_key":
        return f"Using an API key{via}"
    return unnamed[0].upper() + unnamed[1:] if unnamed else "Not signed in: /login, or set OPENAI_API_KEY"


def user_item_text(item: Any) -> str:
    """The text of a message the person sent (any provider's format); "" for other items."""
    if not isinstance(item, dict) or item.get("role") != "user":
        return ""
    content = item.get("content")
    if isinstance(content, str):
        return content
    return " ".join(str(b.get("text", "")) for b in content or [] if isinstance(b, dict))


def short_path(p: Path) -> str:
    home = str(Path.home())
    s = str(p)
    return "~" + s[len(home):] if s == home or s.startswith(home + os.sep) else s


# ---- Markdown in the terminal ------------------------------------------------------------------------------------- #
# headings bold (the first level also italic and underlined) without their #s; code blocks unindented and unboxed;
# "-" and "1." for list items; tables in full boxes; a rule is "---"
class _Heading(Heading):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        self.text.justify = "left"
        yield self.text


class _CodeBlock(CodeBlock):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        code = str(self.text).rstrip()
        if self.lexer_name in ("", "text", "default", "plaintext"):
            yield Text(code, style="markdown.code")
            return
        yield Syntax(code, self.lexer_name, theme=self.theme, word_wrap=True, background_color="default")


class _ListItem(ListItem):
    def render_bullet(self, console: Console, options: Any) -> Any:
        lines = console.render_lines(self.elements, options.update(width=options.max_width - 2), style=self.style)
        for first, line in loop_first(lines):
            yield Segment("- " if first else "  ", console.get_style("markdown.item.bullet", default="none"))
            yield from line
            yield Segment("\n")

    def render_number(self, console: Console, options: Any, number: int, last_number: int) -> Any:
        width = len(str(last_number)) + 2
        lines = console.render_lines(self.elements, options.update(width=options.max_width - width), style=self.style)
        for first, line in loop_first(lines):
            yield Segment(f"{number}.".ljust(width) if first else " " * width,
                          console.get_style("markdown.item.number", default="none"))
            yield from line
            yield Segment("\n")


class _Table(TableElement):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        table = Table(box=box.SQUARE, show_lines=True, style="markdown.table.border")
        if self.header is not None and self.header.row is not None:
            for column in self.header.row.cells:
                heading = column.content.copy()
                heading.justify = "center"
                table.add_column(heading)
        if self.body is not None:
            for row in self.body.rows:
                table.add_row(*[cell.content for cell in row.cells])
        yield table


class _Rule(HorizontalRule):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        yield Text("---", style="markdown.hr")


class Md(Markdown):
    elements = {**Markdown.elements, "heading_open": _Heading, "fence": _CodeBlock, "code_block": _CodeBlock,
                "list_item_open": _ListItem, "table_open": _Table, "hr": _Rule}

    def __init__(self, text: str, code_theme: Any = "ansi_dark") -> None:
        # show links as text and address: terminal hyperlinks (OSC 8) came out of the full screen as "8;id=…;https://…"
        super().__init__(clean(text), code_theme=code_theme, hyperlinks=False)


class Deferred:
    """A renderable built when it is drawn, at the width it is drawn at: the full screen draws its log again when
    the terminal's width changes (a resize, Cmd+/Cmd-), and what was fitted to the old width is fitted anew."""

    def __init__(self, build: Any, tag: str = "") -> None:
        self.build = build
        self.redraw: Any = None              # set by the full screen's log once printed there
        self.tag = tag                       # "user": a message of yours, which Alt-↑ and Alt-↓ move between

    def bind(self, redraw: Any) -> None:
        self.redraw = redraw

    def changed(self) -> None:
        """Draw it again where it was printed (the full screen only; elsewhere it is printed once, when final)."""
        if self.redraw:
            self.redraw()

    def __rich_console__(self, console: Console, options: Any) -> Any:
        yield self.build()


def command_help(width: int, groups: list[tuple[str, dict[str, str]]], shortcuts: list[tuple[str, str]]) -> Group:
    """The available commands by group, then the keys in as many columns as the width takes."""
    room = width - 4                      # beside the margin and the keys' own indent
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column(style="dim")
    for n, (title, group) in enumerate(groups):
        if n:
            table.add_row("", "")
        table.add_row(Text(title, style="title"), "")
        for name, about in group.items():
            table.add_row(Text("  " + name, style="accent"), about)
    keys = shortcuts + [("\\ enter", "new line"), ("?", "these keys")]
    key_w, what_w = max(len(k) for k, _ in keys), max(len(w) for _, w in keys)
    cols = max(1, min(3, (room + 2) // (key_w + what_w + 4)))
    rows = -(-len(keys) // cols)
    grid = Table.grid(padding=(0, 2))
    for _ in range(cols):
        grid.add_column(style="accent", no_wrap=True, min_width=key_w)
        grid.add_column(style="dim", no_wrap=True, min_width=what_w)
    for r in range(rows):                        # down the columns, as the footer's `?` lists them
        cells: list[str] = []
        for c in range(cols):
            i = c * rows + r
            cells += list(keys[i]) if i < len(keys) else ["", ""]
        grid.add_row(*cells)
    return Group(table, Text(""), Text("Keys", style="title"), Padding(grid, (0, 0, 0, 2)))


def summary_text(scripts: list[str], active: bool) -> Text:
    # Count tool calls, not shell commands: a script may run several commands or none at all.
    t = Text("Running " if active else "Ran ")
    t.append(str(len(scripts)), style="bold")
    t.append(" mlld script" + ("s" if len(scripts) != 1 else ""))
    if active:
        t.append("…")
    return t


ESCAPES = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]"
                     r"|[\x00-\x08\x0b-\x1f\x7f]")


def plain_line(line: str) -> str:
    """A line of a command's output as text to show in a cell grid: its colours and other escapes left out."""
    return ESCAPES.sub("", line.expandtabs(4))


def clean(text: Any) -> str:
    """Text from the model or a command with terminal control sequences removed: written raw, they act on the
    terminal (clear the screen, move the cursor, set the clipboard) instead of being read. Newlines and tabs stay."""
    return ESCAPES.sub("", str(text))


def paste_lines(data: str) -> int:
    """Lines in pasted text as an editor counts them: a newline at the end starts no line of its own."""
    return data.rstrip("\n").count("\n") + 1


STOPPED = "[stopped]"     # the result of a command the person stopped with Esc, which never sent one


def bash_parts(result: str, failures: list[int] | None = None) -> tuple[str, bool | None, str]:
    """A bash result as (output, succeeded, status such as "2.0s" or "exit 1 · 2.0s")."""
    body, _, tail = result.rpartition("\n")
    if not tail.startswith("["):
        body, tail = result, ""
    unknown = tail.startswith("[status unavailable") or result == "[withheld: secret]"
    ok = None if unknown else tail.startswith("[exit 0")
    parts = tail.strip("[]").split(", ") if tail else ["not run"]
    return body, ok, " · ".join(parts[1:] if ok else parts) + export.command_warning(failures)


class Commands:
    """The mlld scripts between two other things on the thread, shown as one summary line once they are done."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []      # command, result (None while it runs)
        self.done = False
        self.block: Deferred | None = None
        self.printed = False


def tail_lines(body: str, limit: int, hint: str = "") -> list[str]:
    """The last *limit* lines of a command's output, where a failure says why; what is left out is counted first."""
    lines = body.rstrip("\n").splitlines()
    if len(lines) <= limit:
        return lines
    return [f"… +{len(lines) - limit + 1} earlier lines{hint}"] + lines[-(limit - 1):]


_rich_wrap = Text.wrap


def _wrap(self: Text, console: Console, width: int, **kwargs: Any) -> Lines:
    """Text.wrap, and on the full screen a mark at the end of each line it wrapped, which a copy joins to the next
    (rich wraps a line of the text on its own and does not say where it did)."""
    if not isinstance(console.file, tui.ScreenLog):
        return _rich_wrap(self, console, width, **kwargs)
    out = Lines()
    for piece in self.split(allow_blank=True):
        lines = list(_rich_wrap(piece, console, width, **kwargs))
        if len(lines) > 1:
            source = piece.copy()
            source.expand_tabs(kwargs.get("tab_size", 8))
            text, at = source.plain, 0
            for k, line in enumerate(lines[:-1]):
                shown, after = line.plain.strip(), lines[k + 1].plain.strip()
                if not shown or not after:
                    continue
                at = text.find(shown, at)
                end = at + len(shown) if at >= 0 else -1
                nxt = text.find(after, end) if end >= 0 else -1
                mark = tui.WRAP_JOIN if nxt == end >= 0 else tui.WRAP_SPACE
                at = max(nxt, 0)
                cut = len(line.plain.rstrip())
                head, tail = line.divide([cut]) if cut < len(line) else (line, Text())
                head.append(mark)
                head.append_text(tail)
                lines[k] = head
        out.extend(lines)
    return out


Text.wrap = _wrap  # type: ignore[method-assign]


def gutter(console: Console, mark: Text, body: Any, rest: Text | None = None) -> Text:
    """*body* rendered beside *mark* (before its first line) and *rest* (before the others; blank by default),
    without padding: no trailing spaces, and no blank lines above or below (rich puts them around lists and tables)."""
    rest = rest if rest is not None else Text(" " * mark.cell_len)
    screen = isinstance(console.file, tui.ScreenLog)
    rows = []
    for line in console.render_lines(body, console.options.update(width=max(console.width - mark.cell_len, 10)), pad=False):
        segs = [seg for seg in line if not seg.control]
        while segs and not segs[-1].text.rstrip() and not _shaded(segs[-1]):
            segs.pop()
        if segs and not _shaded(segs[-1]):
            segs[-1] = Segment(segs[-1].text.rstrip(), segs[-1].style)
        rows.append(segs)
    while rows and not rows[0]:
        rows.pop(0)
    while rows and not rows[-1]:
        rows.pop()
    out = Text()
    for i, segs in enumerate(rows):
        if i:
            out.append("\n")
        out.append_text(mark if i == 0 else rest)
        if screen:                         # a copy starts after it: the thread and the › are not the text
            out.append(tui.TEXT_START)
        for seg in segs:
            out.append(seg.text, seg.style)
    return out


def _shaded(seg: Segment) -> bool:
    bg = seg.style.bgcolor if seg.style else None
    return bg is not None and not bg.is_default


def shimmer(text: str, now: float, p: dict[str, str], theme: str) -> list[tuple[str, str]]:
    """*text* with a slow band of light running along it, in the accent's own hue."""
    return [(f"fg:{c}", ch) for c, ch in zip(meter.shimmer(len(text), now, p, theme == "dark"), text)]


# ----------------------------------------------------------------------------------------------------------------- #
class Spinner:
    """The activity line for headless runs on a terminal (stderr); interactively the input area shows it instead."""

    def __init__(self, stream: Any, draw: bool = True, paint: Any = None) -> None:
        self.stream = stream
        # (frame, words) as the text to write, colours included; without one, the terminal's own magenta and faint
        self.paint = paint or (lambda frame, words: f"\033[35m{frame}\033[0m \033[2m{words}\033[0m")
        self.enabled = draw and bool(getattr(stream, "isatty", lambda: False)())
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self.label: str | None = None
        self.t0 = 0.0

    def start(self, label: str) -> None:
        self.stop()
        self.label, self.t0 = label, time.time()
        if not self.enabled:
            return
        stop, t0 = threading.Event(), self.t0

        def spin() -> None:
            i = 0
            while not stop.wait(0.12):
                self.stream.write("\r" + self.paint(FRAMES[i % len(FRAMES)],
                                                    f"{label}… {tui.duration(time.time() - t0)}") + "\033[K")
                self.stream.flush()
                i += 1
        self._stop, self._thread = stop, threading.Thread(target=spin, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.label = None
        if self._thread and self._stop:
            self._stop.set()
            self._thread.join()
            self._thread = self._stop = None
            self.stream.write("\r\033[K")
            self.stream.flush()


class Renderer:
    """Shows what the agent does. *live* (interactive): a tool call is printed once it ends, with its outcome, while
    the input area shows it running; otherwise its header is printed when it starts."""

    THINKING = ("titles", "full", "off")
    TITLE = re.compile(r"^\s*\*\*(.+?)\*\*\s*", re.S)

    def __init__(self, console: Console, thinking: str = "titles", draw_spinner: bool = True, *, live: bool = False,
                 workdir: Path | None = None, theme: str | None = None) -> None:
        self.c = console
        self.live = live
        self.workdir = Path(workdir) if workdir else Path.cwd()
        self.spinner = Spinner(console.file, draw=draw_spinner and not live, paint=self.paint_spinner)
        self.open: str | None = None        # "text" or "reasoning" while streamed lines are in progress
        self.partial = ""                    # the streamed line not yet complete
        self.md: list[str] = []              # reply lines waiting for the end of their Markdown block
        self.fence = False                   # inside a ``` code block
        self.in_reply = False                # the current reply already has its bullet
        self.thinking = thinking if thinking in self.THINKING else "titles"
        self.summary = ""                    # the reasoning summary part being streamed
        self.summary_shown = 0               # where the paragraph after its title starts
        self.printed = False                 # anything on screen yet (items are separated by a line)
        self.in_turn = False                 # inside a turn: items hang off the thread, gaps are " │"
        self.last_kind: str | None = None
        self.phase: str | None = None        # thinking | writing | tool | results, for the live activity line
        self.phase_t0 = 0.0
        self.tool: tuple[str, dict[str, Any]] | None = None
        self.title: str | None = None        # the reasoning step under way, shown in the activity line until it ends
        self.last_output: tuple[Any, str] | None = None
        self.group: Commands | None = None      # the mlld scripts under way (live)
        self.live_blocks = False             # the console can draw a printed block again (the full screen)
        self.expanded = False                # ctrl+o on the full screen: every command with its whole output
        self.stream_chars = 0                # streamed this turn, for the status line's token count
        self.retrying: str | None = None     # why the model call is being tried again, for the activity line
        self.retry_until = 0.0               # when it is tried again, for the line's countdown
        self.heard = False                   # a byte of this model call has come back
        self.server = "the server"           # who is waited for, by its host name
        self.tool_file: str | None = None    # where the running command's output is being written
        self._tail: tuple[Any, list[str]] = (None, [])
        self.logc: Any = None                # the full screen's LogConsole: lets a retry take a cut reply back
        self.call_state: tuple[Any, ...] | None = None
        self.set_theme(style.detect(theme))

    def paint_spinner(self, frame: str, words: str) -> str:
        """The headless activity line in the theme's colours, as far as this terminal can show them."""
        system = COLOR_SYSTEMS.get(self.c.color_system or "")
        return (self.c.get_style("accent").render(frame, color_system=system) + " "
                + self.c.get_style("dim").render(words, color_system=system))

    def activity(self, turn_t0: float, stopping: bool, queued: list[str], *,
                 result: tuple[str, str] | None = None) -> tui.Fragments:
        """While the model works: a dot that breathes in the accent; what the model is doing (the reasoning
        step by its title, writing, running a command) with a band of light running along it; how long the turn
        has taken, how much has streamed and the key that stops it (here, since a narrow footer has no room for
        it). The script stays under it with its own clock, frozen while waiting for a response, above any
        messages queued for the next step."""
        r, p, now, width = self, self.p, time.time(), self.c.width
        pulse = 0.5 + 0.5 * math.sin(now * 2 * math.pi / meter.BREATH)
        out: tui.Fragments = [(f"fg:{meter.tint(p['dim'], p['accent'], 0.35 + 0.65 * pulse)}", " " + DOT + " ")]
        parts = [tui.duration(now - turn_t0)]
        tokens = round(r.stream_chars / 4)
        if tokens:
            parts.append(f"↓ {kfmt(tokens).lower()} tokens")
        if not stopping:
            parts.append("esc to interrupt")
        doing = "Stopping" if stopping else r.doing()
        while len(parts) > 1 and tui.get_cwidth(doing) + len("  " + " · ".join(parts)) + 5 > width:
            parts.pop()                                   # what is being done comes before the key and the count
        tail = "  " + " · ".join(parts)
        doing = tui.fit(doing, max(width - len(tail) - 6, 12))
        out += shimmer(doing if doing.endswith("…") else doing + "…", now, p, r.theme)
        out.append(("class:dim", tail))
        tool = r.tool
        if tool and tool[0] == "mlld":
            first = (str(tool[1].get("source", "")).strip().splitlines() or [""])[0]
            result = first, tui.duration(now - r.phase_t0)
        if result:
            first, elapsed = result
            clock = " · " + elapsed
            out += [("class:rule", "\n" + PIPE + "  "), ("class:shell", "$ "),
                    ("", tui.fit(first, max(width - 8 - len(clock), 12))), ("class:dim", clock)]
            # the tail of what it has written so far (ctrl+o shows all of it, above)
            for line in [] if r.expanded and self.logc is not None else r.live_tail(TAIL_LINES):
                out += [("class:rule", "\n" + PIPE + "    "),
                        ("class:dim", tui.fit(plain_line(line), max(width - 8, 12)))]
        for n, text in enumerate(queued):
            first = text.splitlines()[0] if text else ""
            note = " · at the next step"
            if n == len(queued) - 1 and tui.get_cwidth(first) + len(note) + 26 <= width:   # only where it fits
                note += " · ↑ takes it back"
            out += [("class:rule", "\n" + PIPE + "  "), ("class:accent", "↳ "),
                    ("class:dim", tui.fit(first, max(width - 8 - len(note), 12)) + note)]
        return out

    def doing(self) -> str:
        """What the model is doing right now, for the activity line: the reasoning step under way by its title,
        else writing, running a command, or thinking. A call tried again counts down to its next attempt and says
        why; a call nothing has come back for yet says it waits for the server (no model thinks without a byte)."""
        if self.tool and self.tool[0] == "mlld":
            return "Running"
        if self.retrying:
            left = math.ceil(self.retry_until - time.time())
            return f"Retrying in {left}s · {self.retrying}" if left > 0 else f"Retrying now · {self.retrying}"
        if self.phase == "thinking" and not self.heard and time.time() - self.phase_t0 > WAIT_NOTE_S:
            return f"Waiting for {self.server} to answer"
        if self.phase == "results":
            if time.time() - self.phase_t0 > WAIT_NOTE_S:
                return "Waiting for model response"
            return "Processing script results"
        return self.title or {"writing": "Writing"}.get(self.phase or "", "Thinking")

    def live_tail(self, limit: int) -> list[str]:
        """The last lines the running command has written so far (read from its output file, at most every 0.2s)."""
        path = self.tool_file
        if not path or limit <= 0:
            return []
        try:
            st = os.stat(path)
        except OSError:
            return []
        key = (path, st.st_size, int(time.time() * 5))
        if self._tail[0] != key:
            with open(path, "rb") as f:
                f.seek(max(st.st_size - 16384, 0))
                text = f.read().decode("utf-8", "replace")
            if st.st_size <= 16384 and self.tool:                  # the file starts with the "$ command" line
                prefix = f"$ {self.tool[1].get('source', '')}\n"
                text = text[len(prefix):] if text.startswith(prefix) else text
            lines = [line.rsplit("\r", 1)[-1] for line in text.replace("\r\n", "\n").rstrip("\n").split("\n")]
            self._tail = (key, [line for line in lines if line.strip()] if text.strip() else [])
        return self._tail[1][-limit:]

    def output_so_far(self) -> str:
        """All the running command has written, for ctrl+o."""
        path = self.tool_file
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace") if path else ""
        except OSError:
            return ""
        return text.removeprefix(f"$ {self.tool[1].get('source', '')}\n") if self.tool else text

    def set_theme(self, name: str) -> None:
        if getattr(self, "theme", None) == name:
            return
        if hasattr(self, "theme"):
            self.c.pop_theme()
        self.theme = name
        self.p = style.PALETTES[name]
        self.syntax = style.syntax_theme(self.p)
        self.c.push_theme(style.rich_theme(self.p))

    # ---- layout helpers ----------------------------------------------------------------------------------------- #
    def gap(self, kind: str, aside: bool = False) -> None:
        # Something said aside (a command typed mid-turn, a notice) leaves a running command's line to finish where it
        # is: ended here it stayed "Running …" for good and the command's output was printed again below.
        if not (aside and self.group and any(c["result"] is None for c in self.group.calls)):
            self.end_group()
        if kind != "reply":
            self.in_reply = False
        if self.printed:
            self.c.print(Text(PIPE, style="rule") if self.in_turn else "")
        self.printed, self.last_kind = True, kind

    def close_turn(self, text: Text) -> None:
        """End the thread with its closing branch: the turn's receipt, or what went wrong."""
        self.close_line()
        self.gap("done")
        self.c.print(Deferred(lambda: gutter(self.c, Text(CLOSE, style="rule"), text)), no_wrap=True, crop=False)
        self.in_turn = False

    def lead(self) -> Text:
        """What a line under the thread starts with: the thread while a turn is open, the same room without one."""
        return Text(PIPE + "  ", style="rule") if self.in_turn else Text("  ")

    def threaded(self, text: Text, lead: Text | None = None) -> Deferred:
        """*text* under the thread, wrapped to the width with the thread running down beside every line of it."""
        lead = lead or self.lead()
        return Deferred(lambda: gutter(self.c, lead, text, lead.copy()))

    def fit(self, text: str, margin: int = 7) -> str:
        return tui.fit(text, max(self.c.width - margin, 20))

    def rel(self, path: str) -> str:
        try:
            p = Path(path)
            return str(p.relative_to(self.workdir)) if p.is_absolute() and p.is_relative_to(self.workdir) else path
        except ValueError:
            return path

    def elbow(self, lines: list[str], style_: str = "dim", indent: str = INDENT) -> Text:
        t = Text()
        for i, line in enumerate(lines):
            t.append("\n" if i else "")
            t.append(indent, style="rule")
            t.append(self.fit(clean(line), len(INDENT) + 1), style=style_)
        return t

    # ---- streamed text ------------------------------------------------------------------------------------------ #
    def close_line(self) -> None:
        self.spinner.stop()
        if self.open:
            if self.partial:
                self.emit(self.partial, self.open)
            self.partial, self.open = "", None
        self.flush_md()

    def flush_md(self) -> None:
        if not self.md:
            return
        text, self.md, self.fence = "\n".join(self.md), [], False
        self.reply(text)

    def reply_block(self, text: str, mark_style: str = "") -> Deferred:
        """Build the same block for a preview and a committed reply, without advancing the thread."""
        rest = Text(PIPE + "  ", style="rule")
        mark = rest if self.in_reply else Text(BRANCH, style="rule")
        if not self.in_reply and mark_style:
            mark.append("✓ ", style=mark_style)
        return Deferred(lambda: gutter(self.c, mark, Md(text, self.syntax), rest))

    def reply(self, text: str, mark_style: str = "") -> None:
        block = self.reply_block(text, mark_style)
        if self.in_reply:
            self.c.print(Text(PIPE, style="rule"))
        else:
            self.gap("reply")
            self.in_reply = True
        self.c.print(block, no_wrap=True, crop=False)
        self.last_kind = "reply"

    def write(self, text: str, kind: str) -> None:
        """Streamed text is shown a line at a time, as each line completes."""
        if self.open != kind:
            self.close_line()
            self.open = kind
        if kind == "text":
            self.phase = "writing"
        if not self.spinner.enabled:
            self.spinner.label = self.spinner.label or ("writing" if kind == "text" else "thinking")
        else:
            self.spinner.stop()
        self.partial += text
        while "\n" in self.partial:
            line, self.partial = self.partial.split("\n", 1)
            self.emit(line, kind)

    def emit(self, line: str, kind: str) -> None:
        """Reply text is rendered as Markdown a block at a time: at a blank line, or when a code fence closes."""
        if kind == "reasoning":
            self.flush_md()
            if line.strip():
                self.c.print(self.threaded(Text(clean(line), style="dim italic"), Text(PIPE + " ", style="rule")))
            return
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            self.md.append(line)
            self.fence = not self.fence
            if not self.fence:
                self.flush_md()
        elif self.fence:
            self.md.append(line)
        elif not stripped:
            self.flush_md()
        else:
            self.md.append(line)

    def retry(self, data: dict[str, Any], *, fallback: bool = False) -> None:
        """A model call is tried again. What the failed attempt had already streamed comes off the screen (the
        retry streams the whole reply again); on the full screen the activity line says why, elsewhere a line."""
        self.spinner.stop()
        streamed = self.partial or self.md or self.open
        self.partial, self.open, self.md, self.fence = "", None, [], False
        self.summary, self.summary_shown, self.title = "", 0, None
        if self.call_state is not None:
            mark, self.printed, self.last_kind, self.in_reply, self.stream_chars = self.call_state
            if self.logc is not None:
                self.logc.drop_from(mark)
                streamed = False
        reason = str(data.get("reason") or "")
        status = (f"HTTP {data['status']}" if data.get("status") else "connection cut" if "cut" in reason
                  else "connection refused" if "refused" in reason
                  else "no answer" if "answer" in reason or "reach" in reason else reason or "failed")
        detail = str(data.get("detail") or "")
        if "refused" in reason and not data.get("status"):
            detail = f"is the server running at {self.server}?"
        self.retrying = f"{status}: {detail}" if detail else status
        attempt, maximum = data.get("attempt", 1), data.get("max_retries")
        if data.get("waiting_for_network"):
            self.retrying = "Waiting for network · " + self.retrying
        if not fallback:
            self.retrying += (f" · {data.get('layer', 'stream')} retry {attempt}/{maximum}" if maximum is not None
                              else f" · attempt {attempt + 1}")
        self.retry_until = data.get("retry_at") or time.time() + float(data.get("wait_s") or 0)
        if fallback:
            self.notice(self.retrying, "warn")
        elif not self.live:
            said = f": {data['detail']}" if data.get("detail") else ""
            count = f"retry {attempt}/{maximum}" if maximum is not None else f"attempt {attempt + 1}"
            self.notice(f"⚠ {data.get('reason')}{said}; retrying in {data.get('wait_s', 0):.1f}s ({count})", "warn")
        if streamed:                               # printed where it cannot be taken back
            self.notice("The reply was cut off; it starts again below.", "dim")
        self.spinner.start("thinking")

    def __call__(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "model_call":
            self.settle()
            self.in_reply = False
            self.retrying, self.heard = None, False
            self.phase, self.phase_t0 = "thinking", time.time()
            self.call_state = (self.logc.mark() if self.logc is not None else 0, self.printed, self.last_kind,
                               self.in_reply, self.stream_chars)
            self.spinner.start("thinking")
        elif kind == "retry":
            self.retry(data)
        elif kind == "transport_fallback":
            self.retry({"reason": data["message"], "detail": data.get("detail", ""), "wait_s": 0}, fallback=True)
        elif kind == "stream":
            self.retrying, self.heard = None, True
            event, d = data["event"], data["data"]
            if event == "response.output_text.delta":
                self.settle()
                self.stream_chars += len(d.get("delta", ""))
                self.write(d.get("delta", ""), "text")
            elif event == "response.reasoning_summary_part.added":
                self.settle()
            elif event == "response.reasoning_summary_text.delta":
                self.stream_chars += len(d.get("delta", ""))
                self.summary += d.get("delta", "")
                self.find_title(final=False)
            elif event == "response.reasoning_summary_part.done":
                self.find_title(final=True)
            elif event in ("response.output_item.done", "response.completed"):
                self.settle()
                if self.open:
                    self.close_line()
                    if event != "response.completed":
                        self.spinner.start("thinking")
        elif kind == "tool_start":
            self.settle()
            self.tool_file, self._tail = data.get("output"), (None, [])
            self.tool_start(data["name"], data["args"])
        elif kind == "tool_end":
            self.tool_end(data["name"], data["args"], str(data["result"]), data.get("command_failures"))
        elif kind == "compaction_start":
            self.spinner.start("compacting context")
        elif kind in ("compaction", "compaction_failed"):
            self.notice(compaction_note(data), "warn" if data.get("error") else "dim")
            self.spinner.start("thinking")
        elif kind == "transcript_edit":
            self.images_viewed(data) if data.get("viewed") else self.context_edit(data)
        elif kind == "delivered":
            self.user(str(data.get("text", "")))

    def find_title(self, final: bool) -> None:
        """Reasoning summaries arrive as "**Title**" followed by a paragraph. While the step is under way its title is
        the activity line; a summary without a bold title gets its first line once complete."""
        if self.title is not None:
            return
        match = self.TITLE.match(self.summary)
        if match:
            self.title, self.summary_shown = match.group(1).strip(), match.end()
        elif final and self.summary.strip():
            first = self.summary.strip().splitlines()[0]
            self.title, self.summary_shown = first[:100], self.summary.index(first) + len(first)

    def settle(self, finished: bool = True) -> None:
        """A reasoning step has ended: titles mode leaves one line in the past tense ("◇ Clarified …"), full mode
        adds the paragraph, off shows nothing. A step cut short keeps its -ing title. The full text stays in the
        transcript either way."""
        self.find_title(final=True)
        title, body = self.title, self.summary[self.summary_shown:].strip()
        self.title, self.summary, self.summary_shown = None, "", 0
        # the interactive conversation leaves thinking out unless /thinking full is set
        if title is None or self.thinking == "off" or (self.live and self.thinking != "full"):
            return
        self.close_line()
        self.gap("reasoning")
        self.c.print(Text(" ◇ " + clean(past_tense(title) if finished else title)))
        if self.thinking == "full":
            for line in body.splitlines():
                if line.strip():                          # under its title, which starts a cell left of a reply
                    self.c.print(self.threaded(Text(clean(line), style="dim italic"), Text(PIPE + " ", style="rule")))
        self.spinner.start("thinking")

    # ---- people ------------------------------------------------------------------------------------------------- #
    def user(self, text: str, attachments: list[str] | None = None) -> None:
        self.close_line()
        self.gap("user")
        lines = text.splitlines() or [""]
        if len(lines) > 12:            # the end stays in sight: a question asked after a long paste is there
            lines = lines[:6] + [f"… {len(lines) - 9} more lines"] + lines[-3:]
        body = Text("\n".join(clean(line) for line in lines), style="bold")
        for label in attachments or []:
            body.append("\n⎿  " + label, style="dim")
        # a shaded band across the full width sets what you sent apart from the thread (the input stays clear)
        def band_() -> Text:
            band = Text(style="band")
            for i, line in enumerate(gutter(self.c, Text(" › ", style="accent.bold"), body).split("\n")):
                line.pad_right(max(self.c.width - line.cell_len, 0))
                band.append_text(Text("\n") + line if i else line)
            return band
        self.c.print(Deferred(band_, tag="user"), no_wrap=True, crop=True)
        self.in_turn = True

    def command(self, text: str) -> None:
        """A slash command as it was typed. Not on a band and not the start of a turn: it is a word to Firmhand,
        not to the model, and its answer follows right under it."""
        self.close_line()
        self.gap("command", aside=True)
        self.c.print(Deferred(lambda: gutter(self.c, Text(" › ", style="accent.bold"), Text(clean(text)))))

    def shell(self, command: str, rc: int, output: str) -> None:
        self.gap("shell")
        head = Text(" ! ", style="shell.bold")
        head.append(clean(command), style="shell")
        self.c.print(head)
        # your own command between turns has no thread to hang on
        # you ran it to see it: most of a screen of it stays in sight, not the model's six lines
        self.output_lines(output, "" if rc == 0 else f"exit {rc}", INDENT if self.in_turn else " " * len(INDENT),
                          keep=max(self.c.height - 12, 20) if self.live else 40)
        self.last_output = (head, output)

    def info(self, renderable: Any, kind: str = "info") -> None:
        """A command's answer, indented under the command (beside the thread when a turn is under way)."""
        self.close_line()
        lead = self.lead()
        self.c.print(Deferred(lambda: gutter(self.c, lead, renderable, lead.copy())), no_wrap=True, crop=False)
        self.printed, self.last_kind = True, kind

    def notice(self, text: str, style_: str = "dim") -> None:
        self.close_line()
        self.gap("notice", aside=True)
        self.c.print(self.threaded(Text(clean(text), style=style_)))

    def interrupted(self) -> None:
        if self.group and self.group.calls and self.group.calls[-1]["result"] is None:
            self.group.calls[-1]["result"] = STOPPED      # its run reads "Ran …", not "Running …", from here on
        self.settle(finished=False)
        t = Text("Interrupted", style="err")
        t.append(" · tell the model what to do instead", style="dim")
        self.close_turn(t)

    # ---- tools -------------------------------------------------------------------------------------------------- #
    def header_parts(self, name: str, args: dict[str, Any], room: int) -> list[tuple[str, str]]:
        """A tool call as (style, text) pieces that fit in *room* cells: $ and the command (its first line, cut
        where the room ends), or the tool's name and arguments."""
        if name == "mlld":
            lines = clean(args.get("source", "")).strip().splitlines() or [""]
            notes = []
            if len(lines) > 1:
                notes.append(("dim", f" +{len(lines) - 1} line{'s' * (len(lines) > 2)}"))
            try:
                if args.get("timeout_s"):
                    notes.append(("dim", f" · timeout {tui.duration(float(args['timeout_s']))}"))
            except (TypeError, ValueError):
                pass
            room -= 2 + sum(len(text) for _, text in notes)
            return [("shell", "$ "), ("", tui.fit(lines[0], max(room, 12))), *notes]
        shown = tui.fit(clean(json.dumps(args, ensure_ascii=False)), max(room - len(str(name)) - 2, 12))
        return [("bold", str(name)), ("", f"({shown})")]

    def header(self, name: str, args: dict[str, Any], meta: Text | None = None,
               parts: list[tuple[str, str]] | None = None, lead: str = BRANCH) -> Text:
        """A branch of the thread: the tool call, and on its right what came of it. On a very wide terminal the
        right edge is taken as column 110, so the outcome stays within sight of the call."""
        edge = min(self.c.width, 110) - 1
        t = Text()
        t.append(lead, style="rule")
        room = edge - len(lead) - (meta.cell_len + 2 if meta else 0)
        for st, piece in parts or self.header_parts(name, args, room):
            t.append(piece, style=st or None)
        if meta:
            t.append(" " * max(2, edge - t.cell_len - meta.cell_len))
            t.append_text(meta)
        return t

    def tool_start(self, name: str, args: dict[str, Any]) -> None:
        self.close_line()
        self.tool, self.phase, self.phase_t0 = (name, args), "tool", time.time()
        if self.live and name == "mlld":
            g = self.group
            if g is None:
                self.gap("tool")
                g = self.group = Commands()
                g.block = Deferred(lambda: self.group_text(g))
                if self.live_blocks:
                    self.c.print(g.block, no_wrap=True, crop=False)
                    g.printed = True
            g.calls.append({"command": str(args.get("source", "")), "args": args, "result": None})
            g.block.changed()
            return
        if self.live:
            return
        self.gap("tool")
        self.c.print(Deferred(lambda: self.header(name, args)))
        if name == "mlld":
            self.spinner.start("running")

    def tool_end(self, name: str, args: dict[str, Any], result: str, failures: list[int] | None = None) -> None:
        self.spinner.stop()
        self.tool, self.phase, self.phase_t0 = None, "thinking", time.time()
        self.tool_file, self.heard = None, True
        if name == "mlld" and self.live and self.group:
            g = self.group
            running = [c for c in g.calls if c["result"] is None]
            if running:
                running[0].update(result=result, command_failures=failures or [])
            body, ok, status = bash_parts(result, failures)
            style = "err" if ok is False else "dim"
            self.last_output = (Deferred(lambda: self.header(name, args, Text(status, style=style))), result)
            g.block.changed()
        elif name == "mlld":
            body, ok, status = bash_parts(result, failures)
            head = Deferred(lambda: self.header(name, args, Text(status, style="err" if ok is False else "dim")))
            if self.live:
                self.gap("tool")
                self.c.print(head)
            self.output_lines(body, "" if self.live or (ok and not failures) else status)
            self.last_output = (head, result)
        else:
            self.result(name, args, False, result.splitlines()[:3])

    def end_group(self) -> None:
        """The run of commands is over: it becomes its summary line (printed now where it could not be drawn live)."""
        g, self.group = self.group, None
        if g is None or g.block is None:
            return
        g.done = True
        if g.printed:
            g.block.changed()
        else:
            self.c.print(g.block, no_wrap=True, crop=False)

    def group_text(self, g: Commands) -> Text:
        """Summary line: "Ran 2 mlld scripts" once done, "Running …" while one runs (the activity line names
        it and times it). A command that failed stays in sight under the summary, with the end of its output; with
        ctrl+o every command is there, with its status and its whole output."""
        if self.expanded:
            return self.group_detail(g)
        commands = [c["command"] for c in g.calls]
        running = bool(g.calls) and g.calls[-1]["result"] is None
        line = summary_text(commands, active=running)
        failed = [c for c in g.calls if c["result"] not in (None, STOPPED) and bash_parts(c["result"])[1] is False]
        if not running:
            line.stylize("dim")
        if failed:
            line.append(f" · {len(failed)} failed", style="err")
        codes = [code for c in g.calls for code in c.get("command_failures", [])]
        if codes:
            line.append(export.command_warning(codes), style="warn")
        if any(c["result"] == STOPPED for c in g.calls):
            line.append(" · stopped", style="dim")
        t = gutter(self.c, Text(BRANCH, style="rule"), line, Text(PIPE + "  ", style="rule"))
        for c in failed[:FAILED_SHOWN]:
            t.append("\n")
            t.append_text(self.failure(c))
        if len(failed) > FAILED_SHOWN:
            more = f"… and {len(failed) - FAILED_SHOWN} more failed"
            more += " (ctrl+o for every command)" if self.live else ""
            lead = Text(PIPE + "    ", style="rule")
            t.append("\n")
            t.append_text(gutter(self.c, lead, Text(more, style="dim"), lead))
        return t

    def failure(self, c: dict[str, Any]) -> Text:
        """A failed command under its run's summary: the command, how it ended, and the end of its output, which is
        where the reason usually is."""
        body, _, status = bash_parts(c["result"], c.get("command_failures"))
        t = self.header("mlld", c["args"], Text(status, style="err"), lead=PIPE + "    ")
        hint = "" if not self.live else " (ctrl+o for all of it)" if self.c.width >= 56 else " (ctrl+o)"
        for line in tail_lines(body, FAILED_LINES, hint):
            t.append("\n")
            t.append(PIPE + "      ", style="rule")
            t.append(self.fit(clean(line), 9), style="dim")
        return t

    def group_detail(self, g: Commands) -> Text:
        """ctrl+o: each command whole (a heredoc's every line), how it ended and all of its output; the one running
        with what it has written so far."""
        t = Text()
        for i, c in enumerate(g.calls):
            if i:
                t.append("\n")
                t.append(PIPE, style="rule")
                t.append("\n")
            if c["result"] is None:
                t.append_text(self.header("mlld", c["args"], Text("running", style="accent")))
                body, ok = (self.output_so_far() if c is g.calls[-1] else ""), True
            else:
                body, ok, status = bash_parts(c["result"], c.get("command_failures"))
                t.append_text(self.header("mlld", c["args"], Text(status, style="err" if ok is False else "dim")))
            for line in str(c["args"].get("source", "")).strip().splitlines()[1:]:
                t.append("\n")
                t.append(PIPE + "  ", style="rule")
                t.append(self.fit(clean("  " + line.expandtabs(4)), 5))
            if c["result"] is None and not body.strip():
                continue
            lines = body.rstrip("\n").splitlines() or ["(no output)"]
            if len(lines) > 500:
                lines = lines[:500] + [f"… +{len(lines) - 500} lines"]
            for line in lines:
                t.append("\n")
                t.append(INDENT, style="rule")
                t.append(self.fit(clean(line), len(INDENT) + 1), style="dim")
        return t

    def result(self, name: str, args: dict[str, Any], ok: bool, lines: list[str]) -> None:
        if self.live:
            self.gap("tool")
            self.c.print(Deferred(lambda: self.header(name, args, None if ok else Text("failed", style="err"))))
        self.c.print(Deferred(lambda: self.elbow(lines, "dim" if ok else "err")))

    def output_lines(self, body: str, status: str = "", indent: str = INDENT, keep: int = 6) -> None:
        lines = body.rstrip("\n").splitlines()
        if len(lines) > keep:
            head, tail = keep // 2, keep - keep // 2 - 1
            more = f"… +{len(lines) - head - tail} lines" + (" (ctrl+o for all of it)" if self.live else "")
            lines = lines[:head] + [more] + lines[-tail:]

        def build() -> Text:
            out = self.elbow(lines or ["(no output)"], "dim", indent)
            if status:
                out.append("\n")
                out.append(indent, style="rule")
                out.append(clean(status), style="err")
            return out
        self.c.print(Deferred(build))

    def expand_last(self) -> None:
        if not self.last_output:
            return
        head, text = self.last_output
        self.close_line()
        self.gap("expand")
        self.c.print(head)
        self.c.print(Deferred(lambda: self.elbow(text.rstrip("\n").splitlines() or [""])), no_wrap=True, crop=False)

    def context_edit(self, data: dict[str, Any]) -> None:
        """The line the context-edit stage ends on, printed the same way (meter.Slam.line)."""
        self.close_line()
        self.gap("edit")
        t = Text(" ◆ ")
        t.append("You edited the context" if data.get("when") == "between turns" else "The model edited its own context",
                 style="bold")
        t.append(" · ", style="dim")
        t.append(edit_note(data))
        self.c.print(t)

    def images_viewed(self, data: dict[str, Any]) -> None:
        """A transcript edit that only put images in, the way the prompt tells the model to view one: a branch of the
        thread like a tool call, not the context-edit stage."""
        self.close_line()
        self.gap("tool")
        t0, t1 = int(data.get("tokens_before") or 0), data.get("tokens_after_est")
        meta = Text(f"≈{'+' if t1 >= t0 else '-'}{kfmt(abs(t1 - t0))} tokens", style="dim") if t0 and t1 is not None else None
        self.c.print(self.header("view_image", {}, meta, parts=[("accent", "◉ "), ("", "Viewed " + viewed_note(data["viewed"]))]))

    # ---- replay of a resumed session ---------------------------------------------------------------------------- #
    def cut_note(self) -> None:
        self.c.print(self.threaded(Text("… the rest of this reply was not kept in the log (sessions before this "
                                        "version cut long replies)", style="dim"), Text(PIPE + "  ", style="rule")))

    def replay(self, entry: dict[str, Any]) -> None:
        k = entry["kind"]
        if k == "user":
            n = int(entry.get("images") or 0)
            self.user(entry["text"], [f"{n} image{'s' * (n != 1)}"] if n else None)
        elif k == "assistant":
            self.close_line()
            self.in_reply = False
            self.write(entry["text"] + "\n", "text")        # the same Markdown blocks as when it streamed
            self.close_line()
            if entry.get("partial"):
                self.cut_note()
        elif k == "finish":
            self.in_reply = False
            if entry["summary"].strip():
                self.reply(entry["summary"], mark_style="ok")
            if entry.get("partial"):
                self.cut_note()
        elif k == "edit":
            data = {"when": "between turns" if entry["you"] else "", "before": entry["before"], "after": entry["after"],
                    "tokens_before": entry.get("tokens_before"), "tokens_after_est": entry.get("tokens_after_est"),
                    "images_before": entry.get("images_before"), "images_after": entry.get("images_after"),
                    "viewed": entry.get("viewed")}
            self.images_viewed(data) if data["viewed"] else self.context_edit(data)
        elif k in ("compaction", "compaction_failed"):
            self.notice(compaction_note(entry), "warn" if entry.get("error") else "dim")
        elif k == "interrupt":
            self.interrupted()
        elif k == "turn_end" and entry.get("status") not in (None, "replied", "done"):
            self.close_turn(Text(f"{entry['status']}: {entry.get('summary') or ''}".rstrip(": "), style="err"))
        elif k == "mlld" and entry.get("stopped") and not entry.get("result") and "_truncated" not in entry["args"]:
            self.tool_start("mlld", entry["args"])          # stopped with Esc: "Ran … · stopped", as it read live
            self.tool_end("mlld", entry["args"], STOPPED)
        elif k == "mlld" and entry.get("result") and "_truncated" not in entry["args"]:
            # as it looked live: the call, its status, and the head and tail of the output
            r = entry["result"]
            tail = (f"[killed after {r.get('duration_s')}s timeout]" if r.get("killed")
                    else f"[exit {r.get('exit_code')}, {float(r.get('duration_s') or 0):.1f}s]")
            self.tool_start("mlld", entry["args"])
            self.tool_end("mlld", entry["args"], export.bash_output(entry).rstrip("\n") + "\n" + tail,
                          r.get("command_failures"))
        elif k in ("mlld", "apply_patch", "view_image"):
            r = entry.get("result") or {}
            ok = (r.get("exit_code") == 0 and not r.get("killed")) if k == "mlld" else r.get("ok", True) is not False
            self.gap("tool")
            args = entry["args"] if "_truncated" not in entry["args"] else {"source": entry["args"]["_truncated"]}
            self.c.print(Deferred(lambda: self.header(k, args, None if ok and r else Text("failed", style="err"))))


# ----------------------------------------------------------------------------------------------------------------- #
def said_item(provider: str, text: str) -> dict[str, Any] | None:
    """What the model had written of a reply when it was stopped, as an item of its transcript in *provider*'s
    format (None for one this does not know): the model reads on from there, as the person saw it."""
    if provider == providers.RESPONSES:
        return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}
    if provider == providers.CHAT:
        return {"role": "assistant", "content": text}
    if provider == providers.ANTHROPIC:
        return {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return None


class PasteBuffer:
    """Placeholder, attachment and recall handling shared by the terminal editors."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd
        self.images: dict[int, tuple[str, bytes]] = {}
        self.image_paths: dict[int, str] = {}          # an image pasted as a file: its path, for the history
        self.pastes: dict[int, str] = {}

    def image_budget(self) -> int:
        raise NotImplementedError

    def flash(self, text: str) -> None:
        raise NotImplementedError

    def add_image(self, data: bytes, label: str) -> str:
        try:
            data = attachments.prepare(data, self.image_budget())
        except ValueError as exc:
            self.flash(f"{label} was not attached ({exc})")
            return ""
        n = len(self.images) + 1
        self.images[n] = (label, data)
        return f"[Image #{n}]"

    def expand_pastes(self, text: str) -> str:
        for n, body in self.pastes.items():
            text = text.replace(f"[Pasted text #{n} +{paste_lines(body)} lines]", body)
        return text

    def for_history(self, text: str) -> str:
        """What ↑ brings back of a sent message: pasted text whole, an image file by its path (it attaches again);
        a clipboard image, which nothing can bring back, is left out."""
        text = self.expand_pastes(text)
        for n, path in self.image_paths.items():
            text = text.replace(f"[Image #{n}]", shlex.quote(path))
        return re.sub(r"\[Image #\d+\] ?", "", text)

    def paste_image(self) -> str | None:
        data = inputs.clipboard_image()
        if not data:
            self.flash("No image on the clipboard (Cmd+V pastes text)")
            return None
        token = self.add_image(data, "clipboard")
        return token + " " if token else None

    def on_paste(self, data: str) -> str:
        path = inputs.image_path(data, self.cwd)
        if path:
            try:
                token = self.add_image(attachments.read(path), path.name)
            except OSError:
                self.flash(f"{path.name} could not be read")
                return ""
            if token:
                self.image_paths[len(self.images)] = str(path)
                return token + " "
        lines = paste_lines(data)
        if len(data) > 1500 or lines > 20:
            n = len(self.pastes) + 1
            self.pastes[n] = data
            return f"[Pasted text #{n} +{lines} lines] "
        return data

    def compose(self, text: str) -> tuple[str, list[tuple[str, bytes]], list[str], list[str]]:
        """What the model receives: pasted text expanded, `[Image #n]` and named image files attached. Returns
        (text, images as (label, bytes), attachment labels to show, problems)."""
        text = self.expand_pastes(text)
        images: list[tuple[str, bytes]] = []
        labels: list[str] = []
        budget = self.image_budget()
        problems: list[str] = []
        for n in dict.fromkeys(int(x) for x in re.findall(r"\[Image #(\d+)\]", text)):
            if n in self.images:
                if len(images) >= attachments.IMAGES_MAX:
                    problems.append(f"Only {attachments.IMAGES_MAX} images can be attached per message.")
                    return text, images, labels, problems
                label, data = self.images[n]
                try:
                    data = attachments.prepare(data, budget)  # the model may have changed since paste
                except ValueError as exc:
                    problems.append(f"{label} was not attached ({exc})")
                    continue
                images.append((label, data))
                labels.append(f"[Image #{n}] {label} · {size_text(len(data))}")
        found, notes = inputs.find_images(text, self.cwd, budget, remaining=attachments.IMAGES_MAX - len(images))
        problems.extend(notes)
        for path, data in found:
            images.append((path.name, data))
            labels.append(f"{short_path(path)} · {size_text(len(data))}")
        return text, images, labels, problems

    def forget_inputs(self) -> None:
        self.images.clear()
        self.image_paths.clear()
        self.pastes.clear()


def urlparse_host(api_base: Any) -> str:
    from urllib.parse import urlparse
    return urlparse(str(api_base or "")).netloc or "the server"


# A gateway's model list takes seconds to fetch, and a picker that waits for it feels broken: what was fetched is
# kept for the process (per service, not per key value) and shown at once, and fetched again behind it when old.
MODELS_FRESH_S = 600
WARM = True                                          # off in tests: a fetch nobody asked for would reach fake servers
_models_seen: dict[tuple[str, ...], tuple[float, list[str]]] = {}
_models_warming: set[tuple[str, ...]] = set()
_models_lock = threading.Lock()


def models_key(cfg: dict[str, Any]) -> tuple[str, ...]:
    gw = cfg.get("gateway")
    if gw:
        return ("gateway", str(gw.get("api_base") or ""), str(gw.get("api_key_env") or ""),
                json.dumps(gw, sort_keys=True))
    return (str(cfg.get("provider") or "openai-responses"), str(cfg.get("api_base") or ""),
            str(cfg.get("api_key_env") or ""), str(cfg.get("auth") or "auto"))


def models_scope(cfg: dict[str, Any]) -> str:
    """An opaque picker identity: connection edits invalidate lists without exposing connection details."""
    identity = (cfg.get("connection_id") or "current", models_key(cfg))
    return hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()


def list_models(cfg: dict[str, Any]) -> list[str]:
    """The models a session with this config can switch to, fetched now (and kept for models_now). Raises
    LookupError (with what to do) without a key."""
    got = _fetch_models(cfg)
    with _models_lock:
        _models_seen[models_key(cfg)] = (time.time(), list(got))
    return got


def effort_label(effort: Any, offered: list[str]) -> str:
    """How a level is called: "none" is thinking off, and a model that only turns thinking on or off has on/off."""
    if effort == "none":
        return "off"
    return "on" if offered == ["none", "high"] and effort == "high" else str(effort)


def efforts_text(offered: list[str]) -> str:
    names = [effort_label(e, offered) for e in offered]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def models_reply(cfg: dict[str, Any]) -> dict[str, Any]:
    """A model list for the browser (the connection's saved list when it has one), with the reasoning efforts each
    listed model takes at this service."""
    models = offered_models(cfg)
    return {"models": models, "current": cfg.get("model"), "models_scope": models_scope(cfg),
            "efforts": session.effort_menu(cfg, [name for name in models if isinstance(name, str)])}


def models_now(cfg: dict[str, Any]) -> list[str]:
    """The list at once when it was fetched before (fetched again in the background when old), else fetched now."""
    hit = _models_seen.get(models_key(cfg))
    if hit is None:
        return list_models(cfg)
    warm_models(cfg)
    return list(hit[1])


def offered_models(cfg: dict[str, Any]) -> list[str]:
    """The models a picker offers: the connection's saved list when it has one, else discovery now."""
    saved = connections.saved_models(cfg)
    return list(saved) if saved is not None else models_now(cfg)


def warm_models(cfg: dict[str, Any]) -> None:
    """Fetch the list in the background unless it is fresh or on its way, so a picker opens without waiting."""
    key = models_key(cfg)
    with _models_lock:
        hit = _models_seen.get(key)
        if not WARM or key in _models_warming or (hit and time.time() - hit[0] < MODELS_FRESH_S):
            return
        _models_warming.add(key)

    def fetch() -> None:
        try:
            list_models(cfg)
        except Exception:  # noqa: BLE001  (no key, no network: the picker says so when it is opened)
            pass
        finally:
            with _models_lock:
                _models_warming.discard(key)
    threading.Thread(target=fetch, name="firmhand-models", daemon=True).start()


def _fetch_models(cfg: dict[str, Any]) -> list[str]:
    provider = str(cfg.get("provider") or "openai-responses")
    if provider == providers.COPILOT:
        from firmhand.runtime import copilot
        result = copilot.invoke("models")
        copilot.remember(result["status"])
        return [m["slug"] for m in result["models"]]
    gw = cfg.get("gateway")
    if gw:                                           # every model the gateway serves, whichever API it takes
        return [m["slug"] for m in auth.list_models(providers.api_key(str(gw.get("api_key_env") or "")),
                                                    str(gw["api_base"]))]
    if cfg.get("auth") == "google":                  # Vertex AI lists no models for its Chat or Claude routes
        raise connections.DiscoveryGuidance(auth.google_problem() or "Vertex AI does not list its models here; enter "
                                            "a model ID, like google/gemini-4-neon or claude-opus-5-5.")
    official = str(cfg.get("api_base") or "").rstrip("/") == providers.get(providers.RESPONSES).api_base
    if provider == "openai-responses" and official and plan_signs(cfg):
        # Not shortened: the server rotates the refresh token before it answers, so a refresh cut off at 5 s leaves a
        # retired token behind and the next refresh signs the person out.
        token = auth.Store().access_token()
        models = session.refresh_models(token, cfg["api_base"], timeout=5)
        return [m["slug"] for m in models if m.get("visibility", "list") == "list" and m.get("slug")]
    key = None if cfg.get("auth") == "none" else providers.api_key(str(cfg.get("api_key_env") or ""))
    if provider == "anthropic":
        if not key:
            raise connections.DiscoveryGuidance("No Anthropic API key: `firmhand login anthropic` saves one "
                                                f"(or set ${cfg.get('api_key_env')}).")
        return [m["slug"] for m in session.refresh_models(key, cfg["api_base"], provider, timeout=5)]
    can_list = key or provider == "openai-chat" or cfg.get("auth") == "none"
    return [m["slug"] for m in auth.list_models(key, cfg["api_base"])] if can_list else []


def code_blocks(text: str) -> list[tuple[str, str]]:
    """The fenced code blocks of a reply, as (language, code)."""
    return [(m.group(2).strip(), m.group(3).rstrip("\n"))
            for m in re.finditer(r"^ {0,3}(```|~~~)[ \t]*([^\n`]*)\n(.*?)^ {0,3}\1[ \t]*$", text, re.M | re.S)]
