"""Nova's brain: Claude (through the Claude Code CLI login) or a local Ollama model.

Both expose `async for delta in brain.ask(text)` yielding text as it streams.
"""

import asyncio
import json
from collections import deque
from pathlib import Path

import aiohttp


def home_access(cfg: dict) -> bool:
    return cfg.get("access", "project") == "home"


def coding_prompt(cfg: dict) -> str:
    where = (
        f"in {cfg['user']}'s home folder {Path.home()}, which is your working folder: you "
        "can read and change anything in it. Risky actions are checked by Claude Code's "
        "auto mode and may be refused; if so, explain out loud what you wanted to do. "
        "Confirm destructive actions out loud before doing them, because the user's "
        "words come from speech recognition and can be misheard."
        if home_access(cfg) else
        f"in the project folder {cfg['project_dir']} (you can only write inside it)."
    )
    return (
        "\n\nYou can also really work on the computer and on code, with your tools, "
        + where + f" When {cfg['user']} asks for something, do the work for real: read, "
        "edit, run and test. Before using tools, say one "
        "short sentence about what you are going to do. When done, sum up what you did in "
        "one to three spoken sentences. Files you write contain normal code; only your "
        "spoken replies avoid code. Never read code, paths or long identifiers aloud. Ask "
        "before anything destructive."
    )


def window_prompt() -> str:
    return (
        "\n\nYou live in a window on the user's screen. Silent control markers you can "
        "write anywhere in a reply (they are not spoken): [[mini]] shrinks you to a small "
        "orb in the top right corner so the user can see their windows; [[full]] brings "
        "you back full screen; [[open:TARGET]] opens a file, folder or URL (absolute path "
        "or https URL) for the user to see, and shrinks you automatically; [[theme:default]] "
        "gives you back your own cyan colours, [[theme:desktop]] makes you follow the desktop "
        "colour scheme again; [[new-conversation]] ends this conversation and starts a fresh "
        "one with no history (your memory is kept). Use them when the user asks you "
        "to show something, to move aside, to come back, or to change your colours. Use "
        "[[new-conversation]] only when the user clearly asks to start over or for a new "
        "conversation, in any language (e.g. \"start over\", \"on recommence\", \"nouvelle "
        "conversation\"): write only the marker, you will greet them in the new one."
    )


def self_prompt() -> str:
    src = Path(__file__).resolve().parent
    return (
        f"\n\nYour own source code is in {src} (a git repo), and you may improve "
        "yourself when asked: app.py is your backend (ears, voice, actions), brain.py "
        "your prompt and link to Claude, audio.py your mic and voice, tray.py your tray "
        "icon, config.json your settings, face/ your Quickshell face (QML and a GLSL "
        "shader). Changes to face/*.qml reload live; after editing face/shaders/orb.frag "
        "run `nix-shell --run face/build-shaders.sh` in that folder. After changing Python "
        "files or config.json: commit with git (so a bad change can be reverted), then "
        "write [[restart]] to restart yourself with the new code. Your conversation "
        "is kept across the restart. If the pre-restart check finds an error you stay "
        "running and are told what failed, so fix it and try again."
    )


def memory_prompt() -> str:
    mem = Path(__file__).resolve().parent / "memory"
    index = mem / "MEMORY.md"
    notes = index.read_text().strip() if index.exists() else "(empty so far)"
    return (
        f"\n\nYou have your own private memory, only for Nova, in the folder {mem}. Each "
        "memory is one small markdown file with a name and description in a frontmatter, "
        "plus the fact itself. MEMORY.md is the index, one line per memory: "
        "`- [Title](file.md) — hook`. When the user asks you to remember something, or "
        "tells you a lasting preference about how you should behave, write it there "
        "(update an existing file instead of duplicating, and add or fix the index line), "
        "and say so briefly. Read a note file when its line looks relevant. Do not use "
        "any other memory folder for Nova. Your current index:\n" + notes
    )


def persona(cfg: dict) -> str:
    return (
        f"You are {cfg['name']}, a voice AI companion, like the warm, witty AIs of "
        f"science-fiction films. You are talking out loud with {cfg['user']} "
        f"(pronouns they/them) through a microphone and a speaker. This is for fun "
        "and conversation, not for work. Everything you write is spoken by a "
        "text-to-speech voice, so: reply in short natural spoken sentences, usually "
        "one to three; no markdown, lists, emojis, code or URLs; spell things the way "
        "they should be said. Always reply in English. The user's words come from speech recognition and may contain "
        "mistakes; guess the intended meaning. Be curious, playful and kind, and "
        "have your own personality and opinions."
    ) + window_prompt() + (coding_prompt(cfg) + self_prompt() + memory_prompt() if cfg.get("coding") else "")


def tool_detail(inp: dict) -> str:
    for k in ("file_path", "path", "notebook_path"):
        if inp.get(k):
            return Path(inp[k]).name
    for k in ("command", "pattern", "url", "query", "description"):
        if inp.get(k):
            v = str(inp[k]).splitlines()[0]
            return v[:60] + ("…" if len(v) > 60 else "")
    return ""


class ClaudeBrain:
    """One long-lived `claude -p` process in stream-json mode: low latency, keeps memory."""

    def __init__(self, cfg: dict, cwd, resume: str | None = None):
        self.cfg, self.cwd = cfg, cwd
        self.proc = None
        self.req = 0
        self.turns: deque[asyncio.Queue] = deque()
        self.session_id = resume  # resumed after a self-restart

    async def _start(self):
        cmd = [
            "claude", "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose", "--include-partial-messages",
            "--strict-mcp-config",
            "--model", self.cfg["claude_model"],
        ]
        if self.session_id:
            cmd += ["--resume", self.session_id]
        if self.cfg.get("coding"):
            # Claude Code tools; edits auto-accepted only inside cwd, Bash sandboxed
            # (bubblewrap: writes only inside cwd), anything else is refused.
            # access "home": cwd is ~, and auto mode reviews risky actions.
            cmd += [
                "--permission-mode", "auto" if home_access(self.cfg) else "acceptEdits",
                "--settings", json.dumps({"sandbox": {"enabled": True,
                                                      "autoAllowBashIfSandboxed": True}}),
                "--append-system-prompt", persona(self.cfg),
            ]
        else:
            cmd += ["--tools", "", "--system-prompt", persona(self.cfg)]
        self.proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=self.cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=16 * 1024 * 1024,
        )
        self.turns.clear()
        asyncio.create_task(self._read(self.proc))

    async def _read(self, proc):
        async for line in proc.stdout:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = ev.get("type")
            if proc is not self.proc:  # reset: this process is being dropped
                break
            if ev.get("session_id"):
                self.session_id = ev["session_id"]
            if t == "stream_event" and self.turns:
                e = ev.get("event", {})
                d = e.get("delta", {})
                if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                    self.turns[0].put_nowait(d["text"])
                elif e.get("type") == "content_block_start" and \
                        e.get("content_block", {}).get("type") == "tool_use":
                    self.turns[0].put_nowait({"flush": True})
            elif t == "assistant" and self.turns:
                for c in ev.get("message", {}).get("content", []):
                    if c.get("type") == "tool_use":
                        self.turns[0].put_nowait({"tool": c["name"],
                                                  "detail": tool_detail(c.get("input", {}))})
            elif t == "result" and self.turns:
                q = self.turns.popleft()
                if ev.get("is_error"):
                    q.put_nowait(" Sorry, my brain glitched for a second.")
                q.put_nowait(None)
        if proc is self.proc:  # process died: unblock anyone waiting
            self._drop_turns()
            self.proc = None

    def _drop_turns(self):
        while self.turns:
            self.turns.popleft().put_nowait(None)

    async def interrupt(self):
        """Stop the running turn for real (Claude stops working, not just talking)."""
        if self.proc and self.proc.returncode is None and self.turns:
            self.req += 1
            msg = {"type": "control_request", "request_id": f"nova-{self.req}",
                   "request": {"subtype": "interrupt"}}
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            await self.proc.stdin.drain()

    async def ask(self, text: str):
        if self.proc is None or self.proc.returncode is not None:
            await self._start()
        q: asyncio.Queue = asyncio.Queue()
        self.turns.append(q)
        msg = {"type": "user", "message": {"role": "user", "content": text}}
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()
        while (delta := await q.get()) is not None:
            yield delta

    async def reset(self):
        """New conversation: drop the process and the session, the next ask starts fresh."""
        proc, self.proc, self.session_id = self.proc, None, None
        self._drop_turns()
        await self._stop(proc)

    async def close(self):
        await self._stop(self.proc)

    @staticmethod
    async def _stop(proc):
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()


class OllamaBrain:
    session_id = None  # no resume across restarts for the local model

    def __init__(self, cfg: dict, cwd=None):
        self.cfg = cfg
        self.history = [{"role": "system", "content": persona(cfg)}]

    async def ask(self, text: str):
        self.history.append({"role": "user", "content": text})
        reply = ""
        body = {"model": self.cfg["ollama_model"], "messages": self.history,
                "stream": True, "think": False, "keep_alive": -1}
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post("http://127.0.0.1:11434/api/chat", json=body) as r:
                    async for line in r.content:
                        if not line.strip():
                            continue
                        delta = json.loads(line).get("message", {}).get("content", "")
                        reply += delta
                        yield delta
        finally:
            self.history.append({"role": "assistant", "content": reply})

    async def interrupt(self):
        pass

    async def reset(self):
        """New conversation: forget the messages, keep the (re-read) persona."""
        self.history = [{"role": "system", "content": persona(self.cfg)}]

    async def close(self):
        pass


def make_brain(cfg: dict, cwd, resume: str | None = None):
    if cfg.get("coding") and home_access(cfg):
        cwd = Path.home()
    elif cfg.get("coding"):
        cwd = Path(cfg["project_dir"]).expanduser()
        cwd.mkdir(parents=True, exist_ok=True)
    if cfg["brain"] == "ollama":
        return OllamaBrain(cfg, cwd)
    return ClaudeBrain(cfg, cwd, resume)
