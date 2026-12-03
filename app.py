#!/usr/bin/env python3
"""Nova: tap or hold Space, talk, and a sci-fi AI answers out loud.

Backend: mic + Whisper, Claude (or a local model through llama-swap), Kokoro voice. Faces connect to it:
the Quickshell overlay (face/) over a Unix socket, or the web page (web/) over a WebSocket.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from audio import MIC_SR, Ears, Mic, Mouth, Player, speakable
import theme
from brain import ai_name, brain_voices, brains, current_brain, make_brain
from panel import Panel
from transcript import Transcript
from tray import Tray

BASE = Path(__file__).resolve().parent
CFG = json.loads((BASE / "config.json").read_text())
SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


SOCK = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "nova.sock"
STATE = Path.home() / ".cache" / "nova" / "state.json"  # carried across self-restarts
RESUMED = bool(os.environ.get("NOVA_RESUMED"))


def save_config(**changes):
    """Remember settings across restarts: update CFG and config.json."""
    CFG.update(changes)
    text = json.dumps(json.loads((BASE / "config.json").read_text()) | changes,
                      indent=2, ensure_ascii=False)
    (BASE / "config.json").write_text(text + "\n")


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
        self.mouth = Mouth(BASE, brain_voices(CFG))
        self.player = Player()
        self.mic = Mic()
        print("loading ears…", flush=True)
        self.ears = Ears(CFG["whisper_model"], CFG["language"], CFG.get("whisper_draft_model"))
        state = {}
        if RESUMED and STATE.exists():
            state = json.loads(STATE.read_text())
        self.brain = make_brain(CFG, BASE, resume=state.get("session_id"))
        self.history = Transcript(BASE / "history", ai_name(CFG), CFG["user"], state.get("history"))
        self.clients: set[web.WebSocketResponse] = set()
        self.faces: set[asyncio.StreamWriter] = set()  # Quickshell face(s) on the Unix socket
        self.mode = state.get("mode", "full")
        self.quit = asyncio.Event()
        self.tray = Tray(self, ai_name(CFG))
        self.tray.follow_theme = bool(CFG.get("follow_theme", True))
        self.tray.brains, self.tray.brain = brains(CFG), CFG.get("brain")
        self.state = "idle"
        self.listening = False
        self.ptt_since, self.ptt_up_ignored = 0.0, False  # see ptt()
        self.working = False
        self.turn: asyncio.Task | None = None
        self.shown = ""  # her subtitle as last sent: what she has said out loud so far
        self.theme = theme.Watcher()
        self.follow_theme = bool(CFG.get("follow_theme", True))

    # ---------- UI ----------
    async def send(self, **msg):
        data = json.dumps(msg)
        for ws in list(self.clients):
            try:
                await ws.send_str(data)
            except ConnectionError:
                self.clients.discard(ws)
        for w in list(self.faces):
            try:
                w.write(data.encode() + b"\n")
                await w.drain()
            except (ConnectionError, RuntimeError):
                self.faces.discard(w)

    async def set_mode(self, mode: str):
        if mode == "toggle":
            mode = "full" if self.mode in ("mini", "hidden") else "mini"
        if mode in ("full", "mini", "hidden"):
            self.mode = mode
            await self.send(t="mode", v=mode)
            self.tray.update(mode=mode)

    def hello(self) -> dict:
        return {"t": "hello", "name": ai_name(CFG), "state": self.state, "mode": self.mode,
                "brain": current_brain(CFG).get("label", CFG["brain"]),
                "coding": bool(CFG.get("coding")) and current_brain(CFG)["provider"] == "claude",
                "theme": self.palette()}

    # ---------- Theme ----------
    def palette(self) -> dict:
        """The faces' colours: the desktop scheme, or {} for Nova's built-in colours."""
        return (self.follow_theme and self.theme.palette) or {}

    async def set_theme(self, which: str):
        """Follow the desktop scheme ("desktop"), use Nova's own colours ("default"), or "toggle"."""
        follow = not self.follow_theme if which == "toggle" else which == "desktop"
        if which not in ("toggle", "desktop", "default") or follow == self.follow_theme:
            return
        self.follow_theme = follow
        save_config(follow_theme=follow)  # remembered across restarts
        await self.send(t="theme", v=self.palette())
        self.tray.update(follow_theme=follow)

    async def theme_loop(self):
        """Follow the desktop colour scheme: tell the faces when it changes."""
        while True:
            if self.theme.poll() is not None and self.follow_theme:
                await self.send(t="theme", v=self.palette())
            await asyncio.sleep(1)

    async def handle(self, m: dict):
        """Messages from any face (Quickshell socket or web page)."""
        t = m.get("t")
        if t == "ptt":
            await self.ptt(bool(m.get("down")))
        elif t == "text" and m.get("text", "").strip():  # debug / typing
            await self.interrupt()
            self.turn = asyncio.create_task(self.converse(typed=m["text"]))
        elif t == "stop":
            await self.interrupt()
        elif t == "mode":
            await self.set_mode(m.get("v", "toggle"))
        elif t == "theme":
            await self.set_theme(m.get("v", "toggle"))
        elif t == "new":
            await self.new_conversation()
        elif t == "brain":
            await self.set_brain(m.get("v", "next"))
        elif t == "quit":
            await self.interrupt()
            await self.send(t="quit")
            self.quit.set()

    async def tray_action(self, action: str):
        if action == "talk":
            await self.ptt_toggle()
        elif action == "toggle":
            await self.set_mode("toggle")
        elif action == "theme":
            await self.set_theme("toggle")
        elif action == "panel":
            await self.open_panel()
        elif action.startswith("brain:"):
            await self.set_brain(action[6:])
        else:
            await self.handle({"t": action})

    async def face_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.faces.add(writer)
        writer.write(json.dumps(self.hello()).encode() + b"\n")
        try:
            async for line in reader:
                try:
                    await self.handle(json.loads(line))
                except json.JSONDecodeError:
                    pass
        finally:
            self.faces.discard(writer)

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
            said = self.player.transcript()
            if said != self.shown:
                self.shown = said
                await self.send(t="ai_said", text=said)
            s = self.current_state()
            if s != self.state:
                self.state = s
                await self.send(t="state", v=s)
                self.tray.update(state=s)
            if not self.clients and not self.faces:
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
    # Every talk key works the same way (Space, the orb, F8): hold it and she sends
    # when you let go, or tap it and she keeps listening until the next press.
    TAP_S = 0.35  # a release sooner than this is a tap
    MIN_AUDIO_S = 0.4  # shorter recordings (a stray tap, a double-click) are dropped

    async def ptt(self, down: bool):
        """down/up of any talk key. A press while listening sends; a release sends only
        after a hold, so a tap leaves her listening."""
        if down:
            if self.listening:  # second press after a tap
                self.ptt_up_ignored = True  # its release must not do anything
                await self.end_listening()
            else:
                self.ptt_up_ignored = False
                await self.start_listening()
        elif self.ptt_up_ignored:
            self.ptt_up_ignored = False
        elif self.listening and time.monotonic() - self.ptt_since >= self.TAP_S:
            await self.end_listening()

    async def ptt_toggle(self):
        """One-shot talk (tray, POST /api/talk): start listening, or send."""
        self.ptt_up_ignored = False
        await (self.end_listening() if self.listening else self.start_listening())

    async def start_listening(self):
        loop = asyncio.get_running_loop()
        await self.interrupt()
        await loop.run_in_executor(None, self.mic.start)
        self.listening = True
        self.ptt_since = time.monotonic()
        await self.send(t="user_draft", text="")
        asyncio.create_task(self.draft_loop())

    async def end_listening(self):
        if not self.listening:
            return
        loop = asyncio.get_running_loop()
        audio = await loop.run_in_executor(None, self.mic.stop)
        self.listening = False
        if len(audio) < self.MIN_AUDIO_S * MIC_SR:
            await self.send(t="user_draft", text="")  # clear the empty draft
            return
        self.turn = asyncio.create_task(self.converse(audio))

    async def draft_loop(self):
        """While the user talks, show a live draft of their words (smaller Whisper model)."""
        loop = asyncio.get_running_loop()
        last = ""
        while self.listening:
            await asyncio.sleep(0.6)
            if not self.listening:
                break
            text = await loop.run_in_executor(None, self.ears.draft, self.mic.snapshot())
            if self.listening and text and text != last:
                last = text
                await self.send(t="user_draft", text=text)

    async def interrupt(self):
        if self.turn and not self.turn.done():
            self.turn.cancel()
            await self.brain.interrupt()
        self.player.clear()

    # ---------- Actions from [[markers]] ----------
    async def act(self, action: str):
        print("action:", action, flush=True)
        if action in ("mini", "full", "hidden"):
            await self.set_mode(action)
        elif action.startswith("theme:"):
            await self.set_theme(action[6:].strip())
        elif action == "restart":
            asyncio.create_task(self.restart())
        elif action == "new-conversation":  # not awaited: it cancels the turn running this
            asyncio.create_task(self.new_conversation())
        elif action.startswith("rename:"):
            await self.rename(action[7:])
        elif action.startswith("brain:"):  # same: the switch cancels this turn
            asyncio.create_task(self.set_brain(action[6:].strip()))
        elif action.startswith("open:"):
            target = action[5:].strip()
            if target.startswith(("http://", "https://")) or Path(target).expanduser().exists():
                subprocess.Popen(["xdg-open", os.path.expanduser(target)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, env=clean_env())
                await self.set_mode("mini")

    # ---------- Self-restart ----------
    async def restart(self):
        """Restart with new code: check it first, keep the conversation, come back."""
        if self.turn and not self.turn.done():
            await asyncio.wait({self.turn})  # let her finish what she is saying
        while self.player.busy:
            await asyncio.sleep(0.1)
        problems = []
        check = subprocess.run(
            [sys.executable, "-m", "py_compile", *[str(f) for f in BASE.glob("*.py")]],
            capture_output=True, text=True)
        if check.returncode:
            problems.append(check.stderr.strip()[-1500:])
        try:
            json.loads((BASE / "config.json").read_text())
        except ValueError as e:
            problems.append(f"config.json is not valid JSON: {e}")
        if problems:
            print("restart cancelled:", problems, flush=True)
            self.turn = asyncio.create_task(self.converse(system=True, typed=(
                "[system] Restart cancelled, the pre-restart check failed:\n"
                + "\n".join(problems) + "\nYou are still running the old code. Fix it, "
                "then restart again.")))
            return
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({"session_id": self.brain.session_id, "mode": self.mode,
                                     "history": self.history.file}))
        log = BASE / "nova.log"
        subprocess.Popen(
            ["sh", "-c", f'sleep 1; "{BASE}/run.sh" >> "{log}" 2>&1 || '
                         f'notify-send "Nova" "Restart failed, see {log}"'],
            env={**clean_env(), "NOVA_RESUMED": "1"}, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("restarting…", flush=True)
        await self.handle({"t": "quit"})

    # ---------- Startup greeting ----------
    async def greet(self, wait: bool = True):
        """Once per launch (main() only; Super+A just toggles the window via set_mode).
        After a self-restart she says she is back, otherwise a short hello."""
        if not RESUMED and not CFG.get("greet", True):
            return
        for _ in range(60 if wait else 0):  # up to 30 s for the face (none: voice only)
            if self.faces or self.clients or self.listening or self.turn:
                break
            await asyncio.sleep(0.5)
        await asyncio.sleep(1)
        if self.listening or self.turn:  # the user got there first: don't talk over them
            return
        lang = CFG.get("voice_lang") or CFG.get("language") or "en"
        language = {"en": "English", "fr": "French"}.get(lang, lang)
        if RESUMED:
            note = (f"[system] You just restarted yourself with your new code. Tell "
                    f"{CFG['user']} in one short sentence, in {language}, that you are back.")
        else:
            note = (f"[system] You just started up, it is {time.strftime('%A %H:%M')}. Greet "
                    f"{CFG['user']} out loud in one short, warm, natural sentence, in {language}. "
                    "Vary it every time, no stock line; the time of day can colour it. Don't ask "
                    "how you can help.")
        self.turn = asyncio.create_task(self.converse(system=True, typed=note, lang=lang))

    # ---------- New conversation ----------
    async def new_conversation(self):
        """Start over: fresh history (new Claude session, no resume); memory/ is untouched.
        Tray, keys, POST /api/new and [[new-conversation]] all come here."""
        turn = self.turn
        await self.interrupt()
        if turn and not turn.done():
            await asyncio.wait({turn})  # let the cancelled turn wind down
        self.history.new(self.brain.session_id)  # archive the old transcript
        await self.brain.reset()  # session_id is None now, so a restart won't resume the old one
        print("new conversation", flush=True)
        self.player.reset_transcript()
        self.shown = ""
        await self.send(t="clear")
        self.turn = asyncio.create_task(self.converse(system=True, typed=(
            f"[system] {CFG['user']} just started a new conversation. Tell them in one short "
            "sentence that you are starting fresh.")))

    # ---------- Brain switch ----------
    async def set_brain(self, name: str):
        """Switch model ("next" cycles). Conversations don't carry across models, so this
        starts a new one with the new brain (memory/ is kept). Tray, B key, POST /api/brain
        and [[brain:NAME]] all come here. The choice is saved as `brain` in config.json."""
        names = list(brains(CFG))
        if name in ("next", "toggle"):
            cur = CFG.get("brain")
            name = names[(names.index(cur) + 1) % len(names)] if cur in names else names[0]
        if name not in names or name == CFG.get("brain"):
            return
        turn = self.turn
        await self.interrupt()
        if turn and not turn.done():
            await asyncio.wait({turn})
        self.history.new(self.brain.session_id)
        await self.brain.close()
        save_config(brain=name)
        self.brain = make_brain(CFG, BASE)
        label = current_brain(CFG).get("label", name)
        print("brain:", name, flush=True)
        self.player.reset_transcript()
        self.shown = ""
        await self.send(t="clear")
        await self.apply_identity()
        self.tray.update(brain=name)
        self.turn = asyncio.create_task(self.converse(system=True, typed=(
            f"[system] {CFG['user']} just switched to you, {ai_name(CFG)} (running on "
            f"{label}). Greet them in one short sentence, in your own words.")))

    async def apply_identity(self):
        """The current brain's name and voice, everywhere they show."""
        self.mouth.voices = brain_voices(CFG)
        self.history.ai = ai_name(CFG)
        self.tray.update(name=ai_name(CFG))
        await self.send(**self.hello())  # faces show the new name and core

    async def open_panel(self):
        """The control panel (names, voices, brains, history) in the browser."""
        port = int(os.environ.get("NOVA_PORT", CFG["port"]))
        subprocess.Popen(["xdg-open", f"http://127.0.0.1:{port}/panel"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, env=clean_env())
        await self.set_mode("mini")

    async def rename(self, new: str):
        """[[rename:NAME]]: give the current brain a new name (saved in its preset)."""
        new = " ".join(new.split()).strip(" .,!?\"'")[:30]
        if not new or new == ai_name(CFG):
            return
        CFG["brains"][CFG["brain"]]["name"] = new
        save_config(brains=CFG["brains"])
        print("renamed:", new, flush=True)
        self.brain.refresh()
        await self.apply_identity()

    # ---------- One conversation turn ----------
    async def converse(self, audio=None, typed=None, system=False, lang=None):
        loop = asyncio.get_running_loop()
        self.working = False
        text, reply, tools, end = "", "", [], ""  # for the transcript
        try:
            if typed is not None:
                text, lang = typed, lang or ("fr" if re.search(r"[éèêàçù]", typed) else "en")
            else:
                text, lang = await loop.run_in_executor(None, self.ears.transcribe, audio)
            if not text:
                return
            lang = CFG.get("voice_lang") or (lang if lang in CFG["voices"] else "en")
            if not system:  # system notes (restart results) are not shown as user speech
                await self.send(t="user", text=text)
            (self.history.system if system else self.history.said)(text)
            self.player.reset_transcript()
            self.shown = ""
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
                            tools.append(ev["tool"])
                            self.working = True
                            await self.send(t="tool", name=ev["tool"], detail=ev.get("detail", ""))
                        await flush()
                        started = True
                        continue
                    self.working = False
                    delta, actions = markers.feed(ev)
                    for a in actions:
                        await self.act(a)
                    if not delta:
                        continue
                    reply += delta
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
                rest = markers.flush()
                reply += rest
                buf += rest
                await flush()
                await sentences.put(None)
                await speaker
            finally:
                speaker.cancel()
            while self.player.busy:
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            end = "interrupted"
            raise
        except Exception as e:
            end = f"error: {e}"
            print("turn error:", repr(e), flush=True)
            await self.send(t="error", text=str(e))
        finally:
            self.working = False
            if text:
                self.history.reply(reply, tools, end)

    async def speak(self, sentences: asyncio.Queue, lang: str):
        loop = asyncio.get_running_loop()
        while (s := await sentences.get()) is not None:
            said = speakable(s)
            if said:
                audio = await loop.run_in_executor(None, self.mouth.synth, said, lang)
                self.player.enqueue(audio, re.sub(r"\s+", " ", s).strip())

    # ---------- Web ----------
    async def ws_handler(self, request):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.clients.add(ws)
        await ws.send_str(json.dumps(self.hello()))
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await self.handle(json.loads(msg.data))
        self.clients.discard(ws)
        return ws

    async def api(self, request):
        """Global shortcuts: POST /api/{talk,talk-down,talk-up,stop,toggle,mini,full,new,quit,
        theme,theme-desktop,theme-default,brain,brain-NAME,panel}."""
        cmd = request.match_info["cmd"]
        if cmd == "talk":
            await self.ptt_toggle()
        elif cmd in ("talk-down", "talk-up"):  # F8: press and release binds
            await self.ptt(cmd == "talk-down")
        elif cmd in ("stop", "new", "quit"):
            await self.handle({"t": cmd})
        elif cmd in ("toggle", "mini", "full", "hidden"):
            await self.set_mode(cmd)
        elif cmd in ("theme", "theme-desktop", "theme-default"):
            await self.set_theme(cmd[6:] or "toggle")
        elif cmd == "panel":
            await self.open_panel()
        elif cmd == "brain" or cmd.startswith("brain-"):
            await self.set_brain(cmd[6:] or "next")
        else:
            raise web.HTTPNotFound()
        return web.json_response({"state": self.current_state(), "mode": self.mode,
                                  "theme": "desktop" if self.follow_theme else "default",
                                  "brain": CFG.get("brain")})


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


def clean_env() -> dict:
    """Environment for GUI children, without the nix-shell's library path."""
    env = dict(os.environ)
    env.pop("LD_LIBRARY_PATH", None)
    return env


def open_window(url: str):
    mode = CFG.get("window", "quickshell")
    if mode == "quickshell" and shutil.which("qs"):
        return subprocess.Popen(["qs", "-p", str(BASE / "face" / "shell.qml")],
                                env=clean_env(), stdout=subprocess.DEVNULL,
                                stderr=open(BASE / "face.log", "w"))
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
    return subprocess.Popen(args + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env=clean_env())


async def main():
    nova = Nova()
    app = web.Application()
    app.router.add_get("/ws", nova.ws_handler)
    app.router.add_post("/api/{cmd}", nova.api)
    Panel(nova, CFG, save_config, BASE).routes(app)  # before the static route at /
    app.router.add_get("/", lambda r: web.FileResponse(BASE / "web" / "index.html"))
    app.router.add_static("/", BASE / "web")
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("NOVA_PORT", CFG["port"]))
    await web.TCPSite(runner, "127.0.0.1", port).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"{CFG['name']} online at {url}", flush=True)
    asyncio.create_task(nova.meter_loop())
    asyncio.create_task(nova.theme_loop())
    await nova.tray.start()
    SOCK.unlink(missing_ok=True)
    face_server = await asyncio.start_unix_server(nova.face_conn, path=str(SOCK))
    os.chmod(SOCK, 0o600)

    sock_ino = SOCK.stat().st_ino

    window = None if os.environ.get("NOVA_NO_WINDOW") else open_window(url)
    asyncio.create_task(nova.greet(wait=window is not None))
    try:
        # closing the face (or Ctrl+Q / POST /api/quit) shuts Nova down
        while not nova.quit.is_set() and (window is None or window.poll() is None):
            try:
                await asyncio.wait_for(nova.quit.wait(), 0.5)
            except asyncio.TimeoutError:
                pass
    finally:
        if window and window.poll() is None:
            await asyncio.sleep(0.5)  # let the face quit by itself first
            window.terminate()
        face_server.close()
        if SOCK.exists() and SOCK.stat().st_ino == sock_ino:  # not a newer Nova's socket
            SOCK.unlink()
        nova.history.stop(f"{CFG['name']} stopped", nova.brain.session_id)
        await nova.brain.close()
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
