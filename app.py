#!/usr/bin/env python3
"""Nova: hold Space, talk, and a sci-fi AI answers out loud."""

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from aiohttp import WSMsgType, web

from audio import Ears, Mic, Mouth, Player, speakable
from brain import make_brain

BASE = Path(__file__).resolve().parent
CFG = json.loads((BASE / "config.json").read_text())
SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


class Nova:
    def __init__(self):
        print("loading voice…", flush=True)
        self.mouth = Mouth(BASE, CFG["voices"])
        self.player = Player()
        self.mic = Mic()
        print("loading ears…", flush=True)
        self.ears = Ears(CFG["whisper_model"], CFG["language"])
        self.brain = make_brain(CFG, BASE)
        self.clients: set[web.WebSocketResponse] = set()
        self.state = "idle"
        self.turn: asyncio.Task | None = None

    # ---------- UI ----------
    async def send(self, **msg):
        data = json.dumps(msg)
        for ws in list(self.clients):
            try:
                await ws.send_str(data)
            except ConnectionError:
                self.clients.discard(ws)

    async def set_state(self, s):
        if s != self.state:
            self.state = s
            await self.send(t="state", v=s)

    async def meter_loop(self):
        while True:
            await asyncio.sleep(1 / 30)
            if not self.clients:
                continue
            if self.state == "listening":
                level, bands = self.mic.meter()
            elif self.player.busy:
                level, bands = self.player.meter()
            else:
                level, bands = 0.0, None
            await self.send(t="level", v=round(level, 3),
                            b=[round(x, 3) for x in bands] if bands else None)

    # ---------- Push to talk ----------
    async def ptt(self, down: bool):
        loop = asyncio.get_running_loop()
        if down:
            if self.state == "listening":
                return
            self.interrupt()
            await loop.run_in_executor(None, self.mic.start)
            await self.set_state("listening")
        elif self.state == "listening":
            audio = await loop.run_in_executor(None, self.mic.stop)
            await self.set_state("thinking")
            self.turn = asyncio.create_task(self.converse(audio))

    def interrupt(self):
        if self.turn and not self.turn.done():
            self.turn.cancel()
        self.player.clear()

    async def converse(self, audio=None, typed=None):
        loop = asyncio.get_running_loop()
        try:
            if typed is not None:
                text, lang = typed, "fr" if re.search(r"[éèêàçù]", typed) else "en"
            else:
                text, lang = await loop.run_in_executor(None, self.ears.transcribe, audio)
            if not text:
                await self.set_state("idle")
                return
            lang = lang if lang in CFG["voices"] else "en"
            await self.send(t="user", text=text)
            await self.send(t="ai_start")

            sentences: asyncio.Queue = asyncio.Queue()
            speaker = asyncio.create_task(self.speak(sentences, lang))
            buf, started = "", False
            try:
                async for delta in self.brain.ask(text):
                    await self.send(t="ai", text=delta)
                    buf += delta
                    *done, buf = SENTENCE_END.split(buf)
                    for s in done:
                        await sentences.put(s)
                        started = True
                    # long first sentence: start talking at a comma, don't wait
                    limit = 140 if started else 50
                    if len(buf) > limit and (i := buf.rfind(", ")) > 20:
                        await sentences.put(buf[: i + 1])
                        buf, started = buf[i + 2 :], True
                await sentences.put(buf)
                await sentences.put(None)
                await speaker
            finally:
                speaker.cancel()
            while self.player.busy:
                await asyncio.sleep(0.05)
            await self.set_state("idle")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("turn error:", repr(e), flush=True)
            await self.send(t="error", text=str(e))
            await self.set_state("idle")

    async def speak(self, sentences: asyncio.Queue, lang: str):
        loop = asyncio.get_running_loop()
        while (s := await sentences.get()) is not None:
            s = speakable(s)
            if not s:
                continue
            samples = await loop.run_in_executor(None, self.mouth.synth, s, lang)
            self.player.enqueue(samples)
            await self.set_state("speaking")

    # ---------- Web ----------
    async def ws_handler(self, request):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.clients.add(ws)
        await ws.send_str(json.dumps({"t": "hello", "name": CFG["name"], "state": self.state,
                                      "brain": CFG["brain"]}))
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            m = json.loads(msg.data)
            if m.get("t") == "ptt":
                await self.ptt(bool(m.get("down")))
            elif m.get("t") == "text" and m.get("text", "").strip():  # debug / typing
                self.interrupt()
                await self.set_state("thinking")
                self.turn = asyncio.create_task(self.converse(typed=m["text"]))
            elif m.get("t") == "stop":
                self.interrupt()
                await self.set_state("idle")
        self.clients.discard(ws)
        return ws


def open_window(url: str):
    mode = CFG.get("window", "kiosk")
    if mode == "none" or not shutil.which("firefox"):
        print(f"open {url}", flush=True)
        return None
    profile = Path.home() / ".cache" / "nova" / "firefox"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "user.js").write_text(
        'user_pref("browser.aboutwelcome.enabled", false);\n'
        'user_pref("browser.shell.checkDefaultBrowser", false);\n'
        'user_pref("browser.startup.homepage_override.mstone", "ignore");\n'
        'user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);\n'
        'user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);\n'
        'user_pref("browser.sessionstore.resume_from_crash", false);\n'
        'user_pref("gfx.webrender.all", true);\n'
        'user_pref("gfx.canvas.accelerated", true);\n'
        'user_pref("gfx.canvas.accelerated.force-enabled", true);\n'
    )
    args = ["firefox", "--new-instance", "--name", "nova", "--class", "nova", "--profile", str(profile)]
    if mode == "kiosk":
        args.append("--kiosk")
    return subprocess.Popen(args + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def main():
    nova = Nova()
    app = web.Application()
    app.router.add_get("/ws", nova.ws_handler)
    app.router.add_get("/", lambda r: web.FileResponse(BASE / "web" / "index.html"))
    app.router.add_static("/", BASE / "web")
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("NOVA_PORT", CFG["port"]))
    await web.TCPSite(runner, "127.0.0.1", port).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"{CFG['name']} online at {url}", flush=True)
    asyncio.create_task(nova.meter_loop())

    window = None if os.environ.get("NOVA_NO_WINDOW") else open_window(url)
    try:
        if window:  # closing the window shuts Nova down
            while window.poll() is None:
                await asyncio.sleep(0.5)
        else:
            await asyncio.Event().wait()
    finally:
        await nova.brain.close()
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
