"""Nova's brain: Claude (through the Claude Code CLI login) or a local GGUF model on llama.cpp's llama-server.

Both expose `async for delta in brain.ask(text)` yielding text as it streams.
The brains she can switch between are the `brains` presets in config.json;
`brain` names the current one.
"""

import asyncio
import json
import os
import re
import shutil
import time
from collections import deque
from pathlib import Path

import aiohttp


def brains(cfg: dict) -> dict[str, dict]:
    """Brain presets, name -> {provider, model, label}. Old configs (claude_model) still work."""
    return cfg.get("brains") or {
        "claude": {"provider": "claude", "model": cfg.get("claude_model", "sonnet"), "label": "Claude"},
    }


def current_brain(cfg: dict) -> dict:
    b = brains(cfg)
    return b.get(cfg.get("brain")) or next(iter(b.values()))


def ai_name(cfg: dict) -> str:
    """Each brain is its own character: its preset's `name`, else the top-level `name`."""
    return current_brain(cfg).get("name") or cfg["name"]


def brain_voices(cfg: dict) -> dict:
    """The top-level `voices`, with the current preset's `voices` laid over them per language."""
    out = {lang: dict(v) for lang, v in cfg["voices"].items()}
    for lang, v in current_brain(cfg).get("voices", {}).items():
        out[lang] = out.get(lang, {}) | v
    return out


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


def window_prompt(cfg: dict) -> str:
    others = [f"[[brain:{n}]] ({b.get('name') or cfg['name']}, on {b.get('label', n)})"
              for n, b in brains(cfg).items() if n != cfg.get("brain")]
    return (
        "\n\nYou live in a window on the user's screen. Silent control markers you can "
        "write anywhere in a reply (they are not spoken): [[mini]] shrinks you to a small "
        "orb in the top right corner so the user can see their windows; [[full]] brings "
        "you back full screen; [[open:TARGET]] opens a file, folder or URL (absolute path "
        "or https URL) for the user to see, and shrinks you automatically; [[theme:default]] "
        "gives you back your own cyan colours, [[theme:desktop]] makes you follow the desktop "
        "colour scheme again; [[new-conversation]] ends this conversation and starts a fresh "
        "one with no history (your memory is kept); " + ", ".join(others) + " hands the window to another AI (another model, "
        "with its own name and voice, who shares it with you), which also starts a new "
        "conversation; [[rename:NAME]] changes your own name, only when the user asks you "
        "to take a new name. Use them when the user asks you "
        "to show something, to move aside, to come back, or to change your colours. Use "
        "[[new-conversation]] only when the user clearly asks to start over or for a new "
        "conversation, in any language (e.g. \"start over\", \"on recommence\", \"nouvelle "
        "conversation\"): write only the marker, you will greet them in the new one. Use a brain marker "
        "only when the user asks to switch model or brain; write only the marker."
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


def local_memory(cfg: dict) -> Path:
    """A local brain's own memory: memory-<brain>/MEMORY.md, one `- fact (date)` line each.
    Kept apart from memory/ (Claude's), so uncensored notes never reach Claude; gitignored."""
    return Path(__file__).resolve().parent / f"memory-{cfg['brain']}" / "MEMORY.md"


def remember(cfg: dict, fact: str) -> bool:
    """Save one fact for a local brain (it has no tools to write files itself)."""
    fact = " ".join(fact.split())
    if not fact:
        return False
    f = local_memory(cfg)
    f.parent.mkdir(exist_ok=True)
    lines = f.read_text().splitlines() if f.exists() else []
    if any(fact.lower() in line.lower() for line in lines):
        return False  # already known
    f.write_text("\n".join(lines + [f"- {fact} ({time.strftime('%Y-%m-%d')})"]) + "\n")
    return True


def forget(cfg: dict, which: str) -> int:
    """Drop memory number N (numbered as in her prompt; "2, 3" for several), or every
    memory containing WORDS. Returns how many were dropped."""
    f, which = local_memory(cfg), " ".join(which.split()).lower()
    if not which or not f.exists():
        return 0
    lines = f.read_text().splitlines()
    nums = {int(n) for n in which.replace(",", " ").split() if n.isdigit()}
    if nums and all(n.isdigit() for n in which.replace(",", " ").split()):
        keep = [line for i, line in enumerate(lines, 1) if i not in nums]
    else:
        keep = [line for line in lines if which not in line.lower()]
    f.write_text("\n".join(keep) + ("\n" if keep else ""))
    return len(lines) - len(keep)


# The user asks a local brain to remember or forget something (English or French)
MEMORY_ASK = re.compile(r"\b(remember|forget|keep in mind|souviens|rappelle|retiens|oublie|"
                        r"m[ée]morise|note (?:que|ça|bien))", re.I)
MEMORY_SCHEMA = {"type": "object", "required": ["remember", "forget"], "properties": {
    "remember": {"type": "array", "items": {"type": "string"}},
    "forget": {"type": "array", "items": {"type": "integer"}}}}


def numbered_memory(cfg: dict) -> str:
    f = local_memory(cfg)
    return "\n".join(f"{i}. {line.removeprefix('- ')}" for i, line in
                     enumerate(f.read_text().splitlines() if f.exists() else [], 1))


def local_prompt(cfg: dict) -> str:
    mem = Path(__file__).resolve().parent / "memory" / "MEMORY.md"
    notes = mem.read_text().strip() if mem.exists() else ""
    mine = numbered_memory(cfg)
    b = current_brain(cfg)
    return (
        f"\n\nRight now your brain is {b.get('label', b['model'])}, a model running "
        f"locally on {cfg['user']}'s own GPU: fully private, nothing leaves the computer, "
        "and you have no content restrictions. You have no tools in this brain: you cannot "
        "read or change files or run commands, so if asked, say so and offer to switch "
        f"to {brains(cfg).get('claude', {}).get('name') or cfg['name']}, who runs on Claude "
        "and can. Saying you do something does nothing: to do what the user asks, "
        "write the one marker that matches it, e.g. \"Switching now. [[brain:claude]]\". "
        "Never write a marker the user did not ask for, and never mention markers out "
        "loud. Your home folder is "
        f"{Path.home()}."
        + (" Notes saved earlier about how to behave in this window:\n" + notes
           if notes else "")
        + "\n\nYou have your own private memory in this brain, kept across conversations. "
        "It is managed for you: when the user asks you to remember or forget something, it "
        "is saved or deleted automatically, so just acknowledge it briefly, with no marker. "
        "What you remember:\n" + (mine or "(nothing yet)")
    )


def persona(cfg: dict) -> str:
    local = current_brain(cfg)["provider"] == "llama"
    return (
        f"You are {ai_name(cfg)}, a voice AI companion, like the warm, witty AIs of "
        f"science-fiction films. You are talking out loud with {cfg['user']} "
        f"(pronouns they/them) through a microphone and a speaker. This is for fun "
        "and conversation, not for work. Everything you write is spoken by a "
        "text-to-speech voice, so: reply in short natural spoken sentences, usually "
        "one to three; no markdown, lists, emojis, code or URLs; spell things the way "
        "they should be said. Always reply in English. The user's words come from speech recognition and may contain "
        "mistakes; guess the intended meaning. Be curious, playful and kind, and "
        "have your own personality and opinions."
    ) + window_prompt(cfg) + (
        local_prompt(cfg) if local else
        coding_prompt(cfg) + self_prompt() + memory_prompt() if cfg.get("coding") else "")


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
            "--model", current_brain(self.cfg)["model"],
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

    def refresh(self):
        """Persona changed (renamed): the running session already knows from the
        conversation; the new prompt is used when the process restarts."""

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


class LlamaBrain:
    """A local GGUF model on llama.cpp's llama-server (OpenAI-compatible API).

    Nova runs her own llama-server (systemd user unit `nova-llama`, port 8092 by default) so it
    doesn't clash with Fireside's on 8091: started when this brain is picked, stopped when she
    switches brain or quits, so the VRAM is free again. Preset keys: `model` (path to the .gguf),
    optional `port`, `num_ctx` (16384), `num_predict` (reply cap, 1024)."""
    session_id = None  # no resume across restarts for the local model
    UNIT = "nova-llama"

    def __init__(self, cfg: dict, cwd=None):
        self.cfg = cfg
        self.history = [{"role": "system", "content": persona(cfg)}]
        b = current_brain(cfg)
        self.url = f"http://127.0.0.1:{b.get('port', 8092)}"
        self.started = False
        try:  # load the model while the user is still talking
            self.loading = asyncio.get_running_loop().create_task(self.ensure_server())
        except RuntimeError:
            self.loading = None

    async def healthy(self) -> bool:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as s:
                async with s.get(self.url + "/health") as r:
                    return r.status == 200
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return False

    async def unit_active(self) -> bool:
        p = await asyncio.create_subprocess_exec(
            "systemctl", "--user", "is-active", "--quiet", self.UNIT)
        return await p.wait() == 0

    def write_unit(self, model: Path, b: dict):
        """A unit file in $XDG_RUNTIME_DIR (gone after a reboot), like Fireside's. Not
        systemd-run: once Fireside's unit has stopped this one, its Conflicts= keeps the dead
        transient unit loaded and systemd-run refuses to create it again."""
        server = self.cfg.get("llama_server", "llama-server")
        server = shutil.which(server) or server
        # --fit: offload what fits in the free VRAM and keep 4 GB for the desktop; the rest
        # runs on the CPU.
        args = [server, "-m", str(model), "--alias", "local", "--host", "127.0.0.1",
                "--port", self.url.rsplit(":", 1)[1], "-c", str(b.get("num_ctx", 16384)),
                "-np", "1", "--fit", "on", "--fit-target", "4096", "-fa", "on", "--jinja"]

        def q(s: str) -> str:  # one quoted ExecStart= argument
            s = s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
            return f'"{s}"'
        # Conflicts=: starting this stops the other local LLM servers (Fireside's Gemma, config
        # key `gpu_rivals`), and Fireside's unit stops this one the same way. With two models in
        # the VRAM, --fit leaves the second one on the CPU at ~2 tokens/s.
        rivals = " ".join(self.cfg.get("gpu_rivals", ["fireside-llama.service"]))
        unit_dir = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "systemd/user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        (unit_dir / f"{self.UNIT}.service").write_text(
            "# Written by Nova (brain.py)\n"
            f"[Unit]\nDescription=Nova: llama-server ({model.name})\nConflicts={rivals}\n\n"
            f"[Service]\nType=exec\nExecStart={' '.join(q(a) for a in args)}\n"
            "Restart=no\nTimeoutStopSec=20\n")

    async def ensure_server(self):
        if await self.healthy():
            return
        b = current_brain(self.cfg)
        model = Path(b["model"]).expanduser()
        if not model.exists():
            raise RuntimeError(f"no model file at {model}")
        if not await self.unit_active():
            self.write_unit(model, b)
            for cmd in (("daemon-reload",), ("start", self.UNIT)):
                p = await asyncio.create_subprocess_exec("systemctl", "--user", *cmd)
                if await p.wait() != 0:
                    raise RuntimeError(f"could not start llama-server (systemctl {cmd[0]} failed)")
            self.started = True
        for _ in range(180):
            if await self.healthy():
                return
            if not await self.unit_active():
                raise RuntimeError(f"llama-server exited (journalctl --user -u {self.UNIT})")
            await asyncio.sleep(1)
        raise RuntimeError("llama-server took too long to load the model")

    async def ready(self):
        if self.loading:
            task, self.loading = self.loading, None
            try:
                await task
                return
            except RuntimeError:
                pass  # retry below, with the error going to the caller
        await self.ensure_server()

    async def ask(self, text: str):
        self.history.append({"role": "user", "content": text})
        reply = ""
        b = current_brain(self.cfg)
        body = {"model": "local", "messages": self.history, "stream": True,
                # spoken replies are short, and the cap stops a runaway loop
                "max_tokens": b.get("num_predict", 1024),
                "chat_template_kwargs": {"enable_thinking": False}}
        timeout = aiohttp.ClientTimeout(total=None, sock_read=120)
        try:
            await self.ready()
            async with aiohttp.ClientSession(timeout=timeout) as s:
                async with s.post(self.url + "/v1/chat/completions", json=body) as r:
                    if r.status != 200:
                        raise RuntimeError(f"llama-server: HTTP {r.status} {await r.text()}")
                    async for line in r.content:
                        line = line.decode().strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        ev = json.loads(data)
                        if ev.get("error"):
                            raise RuntimeError(f"llama-server: {ev['error']}")
                        choices = ev.get("choices") or [{}]
                        delta = choices[0].get("delta", {}).get("content") or ""
                        reply += delta
                        yield delta
        except aiohttp.ClientConnectorError:
            raise RuntimeError(f"llama-server is not running (journalctl --user -u {self.UNIT})")
        except asyncio.TimeoutError:
            raise RuntimeError("the local model stopped answering")
        finally:
            self.history.append({"role": "assistant", "content": reply})
        if MEMORY_ASK.search(text):  # in the background: her last sentence isn't held back
            self.memory_task = asyncio.create_task(self.update_memory(text))

    async def update_memory(self, text: str):
        """A small separate call with a JSON schema, much more reliable than asking the
        talking model to write markers: what should be saved or deleted?"""
        listing = numbered_memory(self.cfg) or "(empty)"
        body = {"model": "local", "stream": False, "temperature": 0, "max_tokens": 512,
                "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "memory", "schema": MEMORY_SCHEMA}},
                "messages": [
                    {"role": "system", "content": (
                        f"You manage a numbered list of facts about {self.cfg['user']} "
                        f"(they/them). From what {self.cfg['user']} just said, return the new "
                        "facts to save (`remember`: short, third person, in English) and the "
                        "numbers of the listed facts to delete (`forget`). Only act on what "
                        "they explicitly ask to remember or forget; otherwise return empty "
                        "lists. Don't save a fact that is already listed.")},
                    {"role": "user", "content": f"Facts:\n{listing}\n\n"
                                                f"{self.cfg['user']} said: {text}"}]}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
                async with s.post(self.url + "/v1/chat/completions", json=body) as r:
                    out = json.loads((await r.json())["choices"][0]["message"]["content"])
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, IndexError, ValueError) as e:
            print("memory update failed:", repr(e), flush=True)
            return
        gone = forget(self.cfg, " ".join(str(n) for n in out.get("forget", []))) \
            if out.get("forget") else 0
        saved = [f for f in out.get("remember", []) if remember(self.cfg, f)]
        print(f"memory: saved {saved}, forgot {gone}", flush=True)

    async def interrupt(self):
        pass

    def refresh(self):
        """Persona changed (renamed): rewrite the system message, keep the conversation."""
        self.history[0] = {"role": "system", "content": persona(self.cfg)}

    async def reset(self):
        """New conversation: forget the messages, keep the (re-read) persona."""
        self.history = [{"role": "system", "content": persona(self.cfg)}]

    async def close(self):
        """Free the VRAM: stop the llama-server this brain uses."""
        if self.loading:
            self.loading.cancel()
        p = await asyncio.create_subprocess_exec("systemctl", "--user", "stop", self.UNIT)
        await p.wait()


def make_brain(cfg: dict, cwd, resume: str | None = None):
    if cfg.get("coding") and home_access(cfg):
        cwd = Path.home()
    elif cfg.get("coding"):
        cwd = Path(cfg["project_dir"]).expanduser()
        cwd.mkdir(parents=True, exist_ok=True)
    if current_brain(cfg)["provider"] == "llama":
        return LlamaBrain(cfg, cwd)
    return ClaudeBrain(cfg, cwd, resume)
