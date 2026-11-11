"""Nova's control panel: a web page (web/panel.html) at http://127.0.0.1:<port>/panel.

Brains: rename each one, pick its voice per language (with a spoken preview), switch.
History: browse and read the Markdown transcripts in history/.
Opened from the tray ("Control panel…") or POST /api/panel.
"""

import asyncio
import re
from pathlib import Path

from aiohttp import web

from brain import ai_name, brain_voices, brains, current_brain

# Kokoro voice prefix -> language code it speaks (af_heart: American English, female)
VOICE_LANG = {"a": "en-us", "b": "en-gb", "f": "fr-fr"}
LANG_PREFIXES = {"en": ("a", "b"), "fr": ("f",)}
GREETING = {"en": "Hi {user}, I'm {name}. Do you like this voice?",
            "fr": "Salut {user}, je suis {name}. Tu aimes cette voix ?"}
HISTORY_FILE = re.compile(r"^[\w.-]+\.md$")


class Panel:
    def __init__(self, nova, cfg: dict, save_config, base: Path):
        self.nova, self.cfg, self.save, self.base = nova, cfg, save_config, base

    def routes(self, app: web.Application):
        app.middlewares.append(self.local_only)
        app.router.add_get("/panel", lambda r: web.FileResponse(self.base / "web" / "panel.html"))
        app.router.add_get("/panel/api/state", self.state)
        app.router.add_post("/panel/api/brain/{key}", self.edit_brain)
        app.router.add_post("/panel/api/switch/{key}", self.switch)
        app.router.add_post("/panel/api/preview", self.preview)
        app.router.add_get("/panel/api/history", self.history_list)
        app.router.add_get("/panel/api/history/{file}", self.history_file)

    @web.middleware
    async def local_only(self, request, handler):
        """The panel shows private transcripts: only for pages served from Nova herself
        (no DNS rebinding), and writes only as JSON (no cross-site form posts)."""
        if request.path.startswith("/panel"):
            host = request.host.rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                raise web.HTTPForbidden()
            if request.method == "POST" and request.content_type != "application/json":
                raise web.HTTPUnsupportedMediaType()
        return await handler(request)

    # ---------- Brains ----------
    def voices(self) -> dict[str, list[str]]:
        try:
            names = sorted(self.nova.mouth.kokoro.get_voices())
        except Exception:
            names = sorted({v["voice"] for v in self.cfg["voices"].values()})
        return {lang: [v for v in names if v.startswith(p)]
                for lang, p in LANG_PREFIXES.items() if lang in self.cfg["voices"]}

    async def state(self, request):
        out = {}
        for key, b in brains(self.cfg).items():
            view = {**self.cfg, "brain": key}
            out[key] = {"name": ai_name(view), "label": b.get("label", key),
                        "model": b.get("model", ""), "provider": b.get("provider", ""),
                        "voices": brain_voices(view)}
        return web.json_response({"current": self.cfg.get("brain"), "brains": out,
                                  "voices": self.voices(), "user": self.cfg["user"],
                                  "busy": self.nova.current_state() != "idle"})

    async def edit_brain(self, request):
        key = request.match_info["key"]
        presets = brains(self.cfg)
        if key not in presets:
            raise web.HTTPNotFound()
        if "brains" not in self.cfg:  # old config: write the presets out first
            self.cfg["brains"] = presets
        b = self.cfg["brains"][key]
        body = await request.json()
        if "name" in body:
            name = " ".join(str(body["name"]).split())[:30]
            if not name:
                raise web.HTTPBadRequest(text="empty name")
            b["name"] = name
        known = {v for vs in self.voices().values() for v in vs}
        for lang, v in (body.get("voices") or {}).items():
            if lang not in self.cfg["voices"]:
                continue
            o = b.setdefault("voices", {}).setdefault(lang, {})
            if "voice" in v:
                if v["voice"] not in known:
                    raise web.HTTPBadRequest(text="unknown voice")
                o["voice"], o["lang"] = v["voice"], VOICE_LANG.get(v["voice"][0], "en-us")
            if "speed" in v:
                o["speed"] = round(min(1.5, max(0.6, float(v["speed"]))), 2)
        self.save(brains=self.cfg["brains"])
        if key == self.cfg.get("brain"):  # she is this brain right now: show it live
            self.nova.brain.refresh()
            await self.nova.apply_identity()
        return await self.state(request)

    async def switch(self, request):
        key = request.match_info["key"]
        if key not in brains(self.cfg):
            raise web.HTTPNotFound()
        asyncio.create_task(self.nova.set_brain(key))  # she greets in the new voice
        return web.json_response({"ok": True})

    async def preview(self, request):
        """Say a short hello with a voice, without saving it."""
        body = await request.json()
        voice, lang = body.get("voice", ""), body.get("lang", "en")
        if voice not in {v for vs in self.voices().values() for v in vs}:
            raise web.HTTPBadRequest(text="unknown voice")
        if self.nova.current_state() != "idle":
            return web.json_response({"ok": False, "why": "busy"})
        view = {**self.cfg, "brain": body.get("brain", self.cfg.get("brain"))}
        text = GREETING.get(lang, GREETING["en"]).format(user=self.cfg["user"], name=ai_name(view))
        speed = float(body.get("speed", 1.0))
        loop = asyncio.get_running_loop()
        samples, _ = await loop.run_in_executor(None, lambda: self.nova.mouth.kokoro.create(
            text, voice=voice, speed=min(1.5, max(0.6, speed)), lang=VOICE_LANG.get(voice[0], "en-us")))
        self.nova.player.enqueue(samples, "")
        return web.json_response({"ok": True})

    # ---------- History ----------
    async def history_list(self, request):
        folder = self.base / "history"
        items = []
        for f in sorted(folder.glob("*.md"), reverse=True) if folder.exists() else []:
            text = f.read_text(errors="replace")
            head = text.split("\n", 1)[0].removeprefix("# ")
            said = re.findall(r"^\*\*\d\d:\d\d ([^:*]+):\*\* (.*)$", text, re.M)
            first = next((t for who, t in said if who == self.cfg["user"]), "")
            ais = sorted({who for who, _ in said if who != self.cfg["user"]})
            items.append({"file": f.name, "title": head, "lines": len(said),
                          "first": first[:140], "with": ais})
        return web.json_response(items)

    async def history_file(self, request):
        name = request.match_info["file"]
        f = self.base / "history" / name
        if not HISTORY_FILE.match(name) or not f.is_file():
            raise web.HTTPNotFound()
        return web.Response(text=f.read_text(errors="replace"), content_type="text/markdown")
