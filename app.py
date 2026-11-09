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


def hypr(lua: str):
    """Run Lua in Hyprland (window functions live in ~/.config/caelestia/hypr-user.lua)."""
    if shutil.which("hyprctl"):
        subprocess.Popen(["hyprctl", "eval", lua],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Markers:
    """Pulls [[action]] markers out of streamed text, even when split across deltas."""

    def __init__(self):
        self.pending = ""

    def feed(self, delta: str) -> tuple[str, list[str]]:
        self.pending += delta
        out, actions = "", []
        while True:
            i = self.pending.find("[[")
            if i < 0:
                keep = 1 if self.pending.endswith("[") else 0
                cut = len(self.pending) - keep
                out, self.pending = out + self.pending[:cut], self.pending[cut:]
                return out, actions
            j = self.pending.find("]]", i)
            if j < 0:
                out, self.pending = out + self.pending[:i], self.pending[i:]
                return out, actions
            out += self.pending[:i]
            actions.append(self.pending[i + 2 : j].strip())
            self.pending = self.pending[j + 2 :]

    def flush(self) -> str:
        out, self.pending = self.pending, ""
        return out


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
        self.listening = False
        self.working = False
        self.turn: asyncio.Task | None = None

    # ---------- UI ----------
    async def send(self, **msg):
        data = json.dumps(msg)
        for ws in list(self.clients):
            try:
                await ws.send_str(data)
            except ConnectionError:
                self.clients.discard(ws)

    def current_state(self) -> str:
        if self.listening:
            return "listening"
        if self.player.busy:
            return "speaking"
        if self.turn and not self.turn.done():
            return "working" if self.working else "thinking"
        return "idle"

    async def meter_loop(self):
        while True:
            await asyncio.sleep(1 / 30)
            s = self.current_state()
            if s != self.state:
                self.state = s
                await self.send(t="state", v=s)
            if not self.clients:
                continue
            if s == "listening":
                level, bands = self.mic.meter()
            elif s == "speaking":
                level, bands = self.player.meter()
            else:
                level, bands = 0.0, None
            await self.send(t="level", v=round(level, 3),
                            b=[round(x, 3) for x in bands] if bands else None)

    # ---------- Push to talk ----------
    async def ptt(self, down: bool):
        loop = asyncio.get_running_loop()
        if down:
            if self.listening:
                return
            await self.interrupt()
            await loop.run_in_executor(None, self.mic.start)
            self.listening = True
        elif self.listening:
            audio = await loop.run_in_executor(None, self.mic.stop)
            self.listening = False
            self.turn = asyncio.create_task(self.converse(audio))

    async def interrupt(self):
        if self.turn and not self.turn.done():
            self.turn.cancel()
            await self.brain.interrupt()
        self.player.clear()

    # ---------- Actions from [[markers]] ----------
    def act(self, action: str):
        print("action:", action, flush=True)
        if action in ("mini", "full"):
            hypr(f'nova_mode("{action}")')
        elif action.startswith("open:"):
            target = action[5:].strip()
            if target.startswith(("http://", "https://")) or Path(target).expanduser().exists():
                subprocess.Popen(["xdg-open", os.path.expanduser(target)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                hypr('nova_mode("mini")')

    # ---------- One conversation turn ----------
    async def converse(self, audio=None, typed=None):
        loop = asyncio.get_running_loop()
        self.working = False
        try:
            if typed is not None:
                text, lang = typed, "fr" if re.search(r"[éèêàçù]", typed) else "en"
            else:
                text, lang = await loop.run_in_executor(None, self.ears.transcribe, audio)
            if not text:
                return
            lang = lang if lang in CFG["voices"] else "en"
            await self.send(t="user", text=text)
            await self.send(t="ai_start")

            sentences: asyncio.Queue = asyncio.Queue()
            speaker = asyncio.create_task(self.speak(sentences, lang))
            markers = Markers()
            buf, started = "", False

            async def flush():
                nonlocal buf
                if buf.strip():
                    await sentences.put(buf)
                buf = ""

            try:
                async for ev in self.brain.ask(text):
                    if isinstance(ev, dict):  # tool activity from the coding brain
                        if "tool" in ev:
                            self.working = True
                            await self.send(t="tool", name=ev["tool"], detail=ev.get("detail", ""))
                        await flush()
                        started = True
                        continue
                    self.working = False
                    delta, actions = markers.feed(ev)
                    for a in actions:
                        self.act(a)
                    if not delta:
                        continue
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
                buf += markers.flush()
                await flush()
                await sentences.put(None)
                await speaker
            finally:
                speaker.cancel()
            while self.player.busy:
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("turn error:", repr(e), flush=True)
            await self.send(t="error", text=str(e))
        finally:
            self.working = False

    async def speak(self, sentences: asyncio.Queue, lang: str):
        loop = asyncio.get_running_loop()
        while (s := await sentences.get()) is not None:
            s = speakable(s)
            if s:
                self.player.enqueue(await loop.run_in_executor(None, self.mouth.synth, s, lang))

    # ---------- Web ----------
    async def ws_handler(self, request):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.clients.add(ws)
        await ws.send_str(json.dumps({"t": "hello", "name": CFG["name"], "state": self.state,
                                      "brain": CFG["brain"], "coding": bool(CFG.get("coding"))}))
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            m = json.loads(msg.data)
            if m.get("t") == "ptt":
                await self.ptt(bool(m.get("down")))
            elif m.get("t") == "text" and m.get("text", "").strip():  # debug / typing
                await self.interrupt()
                self.turn = asyncio.create_task(self.converse(typed=m["text"]))
            elif m.get("t") == "stop":
                await self.interrupt()
        self.clients.discard(ws)
        return ws

    async def api(self, request):
        """Global shortcuts: POST /api/talk (toggle listening), /api/stop."""
        cmd = request.match_info["cmd"]
        if cmd == "talk":
            await self.ptt(not self.listening)
        elif cmd == "stop":
            await self.interrupt()
        else:
            raise web.HTTPNotFound()
        return web.json_response({"state": self.current_state()})


FIREFOX_PREFS = """
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
user_pref("browser.sessionstore.resume_from_crash", false);
user_pref("gfx.webrender.all", true);
user_pref("gfx.canvas.accelerated", true);
user_pref("gfx.canvas.accelerated.force-enabled", true);
user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);
user_pref("sidebar.revamp", false);
"""
# Hide all of Firefox's UI: Hyprland sizes the window (full screen or mini orb)
USER_CHROME = """
#navigator-toolbox, #sidebar-main, #sidebar-box { visibility: collapse !important; }
"""


def open_window(url: str):
    mode = CFG.get("window", "app")
    if mode == "none" or not shutil.which("firefox"):
        print(f"open {url}", flush=True)
        return None
    profile = Path.home() / ".cache" / "nova" / "firefox"
    (profile / "chrome").mkdir(parents=True, exist_ok=True)
    (profile / "user.js").write_text(FIREFOX_PREFS)
    (profile / "chrome" / "userChrome.css").write_text(USER_CHROME)
    args = ["firefox", "--new-instance", "--name", "nova", "--class", "nova",
            "--profile", str(profile)]
    if mode == "kiosk":
        args.append("--kiosk")
    return subprocess.Popen(args + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def main():
    nova = Nova()
    app = web.Application()
    app.router.add_get("/ws", nova.ws_handler)
    app.router.add_post("/api/{cmd}", nova.api)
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
