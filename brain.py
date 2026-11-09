"""Nova's brain: Claude (through the Claude Code CLI login) or a local Ollama model.

Both expose `async for delta in brain.ask(text)` yielding text as it streams.
"""

import asyncio
import json
from collections import deque

import aiohttp


def persona(cfg: dict) -> str:
    return (
        f"You are {cfg['name']}, a voice AI companion, like the warm, witty AIs of "
        f"science-fiction films. You are talking out loud with {cfg['user']} "
        f"(pronouns they/them) through a microphone and a speaker. This is for fun "
        "and conversation, not for work. Everything you write is spoken by a "
        "text-to-speech voice, so: reply in short natural spoken sentences, usually "
        "one to three; no markdown, lists, emojis, code or URLs; spell things the way "
        "they should be said. Reply in the language the user speaks (English or "
        "French). The user's words come from speech recognition and may contain "
        "mistakes; guess the intended meaning. Be curious, playful and kind, and "
        "have your own personality and opinions."
    )


class ClaudeBrain:
    """One long-lived `claude -p` process in stream-json mode: low latency, keeps memory."""

    def __init__(self, cfg: dict, cwd):
        self.cfg, self.cwd = cfg, cwd
        self.proc = None
        self.turns: deque[asyncio.Queue] = deque()

    async def _start(self):
        self.proc = await asyncio.create_subprocess_exec(
            "claude", "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose", "--include-partial-messages",
            "--tools", "",
            "--strict-mcp-config",
            "--model", self.cfg["claude_model"],
            "--system-prompt", persona(self.cfg),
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
            if t == "stream_event" and self.turns:
                e = ev.get("event", {})
                d = e.get("delta", {})
                if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                    self.turns[0].put_nowait(d["text"])
            elif t == "result" and self.turns:
                q = self.turns.popleft()
                if ev.get("is_error"):
                    q.put_nowait(" Sorry, my brain glitched for a second.")
                q.put_nowait(None)
        # process died: unblock anyone waiting
        while self.turns:
            self.turns.popleft().put_nowait(None)
        self.proc = None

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

    async def close(self):
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()


class OllamaBrain:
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

    async def close(self):
        pass


def make_brain(cfg: dict, cwd):
    return (OllamaBrain if cfg["brain"] == "ollama" else ClaudeBrain)(cfg, cwd)
