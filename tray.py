"""Nova's tray icon (StatusNotifierItem over D-Bus), shown in Caelestia's bar while she runs.

Same design as nixcfg's tray (~/dotfiles/tools/nixcfg/tray.py), but running in the
backend's own asyncio loop. The icon is a tiny orb drawn here, tinted by Nova's state.
Clicking it switches Nova between full screen and the mini orb; its menu can also
talk, stop, start a new conversation, switch the brain (model) or the theme, or quit.
"""

import asyncio
import os

import numpy as np
from dbus_fast import BusType, PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method, signal

WATCHER = "org.kde.StatusNotifierWatcher"
TINTS = {
    "idle": (79, 209, 255), "listening": (255, 179, 71), "thinking": (167, 139, 250),
    "working": (94, 234, 160), "speaking": (110, 231, 255),
}
LABELS = {
    "idle": "Standing by", "listening": "Listening…", "thinking": "Thinking…",
    "working": "Working…", "speaking": "Speaking…",
}

# Menu item ids (0 is the root).
SHOW, MINI, TALK, STOP, SEP, QUIT, THEME, NEW, BSEP, PANEL = 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
BRAIN0 = 100  # one radio item per brain preset: BRAIN0 + its index


def orb_pixmap(size: int, rgb: tuple[int, int, int]) -> list:
    """A glowing ring with a bright core, as ARGB32 in network byte order."""
    y, x = np.mgrid[0:size, 0:size]
    r = np.hypot(x - (size - 1) / 2, y - (size - 1) / 2) / (size / 2)
    ring = np.exp(-((r - 0.62) / 0.07) ** 2)
    glow = np.exp(-(r / 0.55) ** 2) * 0.55
    core = np.exp(-(r / 0.22) ** 2)
    tint = np.clip(ring + glow, 0, 1)
    a = np.clip(np.maximum(tint, core), 0, 1) * (r < 0.98)
    rgb_arr = np.stack([np.clip(c / 255 * tint + core, 0, 1) for c in rgb], -1)
    px = np.zeros((size, size, 4), np.uint8)
    px[..., 0] = a * 255
    px[..., 1:] = (rgb_arr * 255).astype(np.uint8)
    return [size, size, px.tobytes()]


class Item(ServiceInterface):
    def __init__(self, tray: "Tray") -> None:
        super().__init__("org.kde.StatusNotifierItem")
        self.tray = tray

    @dbus_property(access=PropertyAccess.READ)
    def Category(self) -> "s":
        return "ApplicationStatus"

    @dbus_property(access=PropertyAccess.READ)
    def Id(self) -> "s":
        return "nova"

    @dbus_property(access=PropertyAccess.READ)
    def Title(self) -> "s":
        return self.tray.name

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":
        return "Active"

    @dbus_property(access=PropertyAccess.READ)
    def IconName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def IconPixmap(self) -> "a(iiay)":
        return self.tray.pixmaps()

    @dbus_property(access=PropertyAccess.READ)
    def ToolTip(self) -> "(sa(iiay)ss)":
        return ["", self.tray.pixmaps(), self.tray.name, LABELS.get(self.tray.state, "")]

    @dbus_property(access=PropertyAccess.READ)
    def ItemIsMenu(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def Menu(self) -> "o":
        return "/MenuBar"

    @method()
    def Activate(self, x: "i", y: "i"):
        self.tray.do("toggle")

    @method()
    def SecondaryActivate(self, x: "i", y: "i"):
        self.tray.do("talk")

    @method()
    def ContextMenu(self, x: "i", y: "i"):
        pass

    @method()
    def Scroll(self, delta: "i", orientation: "s"):
        pass

    @signal()
    def NewIcon(self):
        pass

    @signal()
    def NewToolTip(self):
        pass

    @signal()
    def NewTitle(self):
        pass


class Menu(ServiceInterface):
    """The smallest com.canonical.dbusmenu: a flat list of items."""

    def __init__(self, tray: "Tray") -> None:
        super().__init__("com.canonical.dbusmenu")
        self.tray = tray
        self.revision = 1

    def items(self) -> dict[int, dict[str, Variant]]:
        t = self.tray
        busy = t.state not in ("idle",)
        return {
            SHOW: {"label": Variant("s", f"Show {t.name}" if t.mode in ("mini", "hidden") else f"Shrink {t.name}")},
            TALK: {"label": Variant("s", "Send" if t.state == "listening" else "Talk")},
            STOP: {"label": Variant("s", "Stop"), "visible": Variant("b", busy and t.state != "listening")},
            NEW: {"label": Variant("s", "New conversation")},
            BSEP: {"type": Variant("s", "separator")},
            **{BRAIN0 + i: {"label": Variant("s", " · ".join(
                                filter(None, (b.get("name"), b.get("label", n))))),
                            "toggle-type": Variant("s", "radio"),
                            "toggle-state": Variant("i", 1 if n == t.brain else 0)}
               for i, (n, b) in enumerate(t.brains.items())},
            THEME: {"label": Variant("s", "Follow desktop theme"),
                    "toggle-type": Variant("s", "checkmark"),
                    "toggle-state": Variant("i", 1 if t.follow_theme else 0)},
            PANEL: {"label": Variant("s", "Control panel…")},
            SEP: {"type": Variant("s", "separator")},
            QUIT: {"label": Variant("s", f"Quit {t.name}")},
        }

    def props(self, item: int) -> dict[str, Variant]:
        if item == 0:
            return {"children-display": Variant("s", "submenu")}
        return self.items().get(item, {})

    @dbus_property(access=PropertyAccess.READ)
    def Version(self) -> "u":
        return 3

    @dbus_property(access=PropertyAccess.READ)
    def TextDirection(self) -> "s":
        return "ltr"

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":
        return "normal"

    @dbus_property(access=PropertyAccess.READ)
    def IconThemePath(self) -> "as":
        return []

    @method()
    def GetLayout(self, parent: "i", depth: "i", names: "as") -> "u(ia{sv}av)":
        children = [] if parent != 0 or depth == 0 else [
            Variant("(ia{sv}av)", [i, props, []]) for i, props in self.items().items()
        ]
        return [self.revision, [parent, self.props(parent), children]]

    @method()
    def GetGroupProperties(self, ids: "ai", names: "as") -> "a(ia{sv})":
        return [[i, self.props(i)] for i in (ids or [0, *self.items()])]

    @method()
    def GetProperty(self, item: "i", name: "s") -> "v":
        return self.props(item).get(name, Variant("s", ""))

    @method()
    def Event(self, item: "i", event: "s", data: "v", timestamp: "u"):
        if event == "clicked":
            self.clicked(item)

    @method()
    def EventGroup(self, events: "a(isvu)") -> "ai":
        for item, event, _, _ in events:
            if event == "clicked":
                self.clicked(item)
        return []

    @method()
    def AboutToShow(self, item: "i") -> "b":
        return False

    @method()
    def AboutToShowGroup(self, ids: "ai") -> "aiai":
        return [[], []]

    @signal()
    def LayoutUpdated(self) -> "ui":
        return [self.revision, 0]

    def clicked(self, item: int) -> None:
        action = {SHOW: "toggle", TALK: "talk", STOP: "stop", NEW: "new", THEME: "theme", PANEL: "panel", QUIT: "quit"}.get(item)
        if not action and 0 <= item - BRAIN0 < len(self.tray.brains):
            action = "brain:" + list(self.tray.brains)[item - BRAIN0]
        if action:
            self.tray.do(action)


class Tray:
    def __init__(self, nova, name: str) -> None:
        self.nova = nova
        self.name = name
        self.state = "idle"
        self.mode = "full"
        self.follow_theme = True
        self.brains: dict[str, dict] = {}
        self.brain = None
        self._pix: dict[str, list] = {}

    def pixmaps(self) -> list:
        if self.state not in self._pix:
            rgb = TINTS.get(self.state, TINTS["idle"])
            self._pix[self.state] = [orb_pixmap(s, rgb) for s in (22, 32, 64)]
        return self._pix[self.state]

    def do(self, action: str) -> None:
        asyncio.ensure_future(self.nova.tray_action(action))

    def update(self, state: str | None = None, mode: str | None = None,
               follow_theme: bool | None = None, brain: str | None = None,
               name: str | None = None) -> None:
        if follow_theme is not None:
            self.follow_theme = follow_theme
        if brain is not None:
            self.brain = brain
        renamed = name is not None and name != self.name
        if renamed:
            self.name = name
        if not hasattr(self, "item"):
            return
        if renamed:
            self.item.NewTitle()
            self.item.NewToolTip()
        if state and state != self.state:
            self.state = state
            self.item.NewIcon()
            self.item.NewToolTip()
        if mode:
            self.mode = mode
        self.menu.revision += 1
        self.menu.LayoutUpdated()

    async def start(self) -> None:
        try:
            bus = await MessageBus(bus_type=BusType.SESSION).connect()
        except Exception as e:  # no session bus: no tray, Nova still works
            print("tray disabled:", e, flush=True)
            return
        self.item, self.menu = Item(self), Menu(self)
        bus.export("/StatusNotifierItem", self.item)
        bus.export("/MenuBar", self.menu)
        name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        await bus.request_name(name)

        async def register() -> None:
            try:
                node = await bus.introspect(WATCHER, "/StatusNotifierWatcher")
                watcher = bus.get_proxy_object(WATCHER, "/StatusNotifierWatcher", node)
                await watcher.get_interface(WATCHER).call_register_status_notifier_item(name)
            except Exception:
                pass  # no tray yet: registered when one starts

        # Register again whenever the tray restarts (e.g. Caelestia reloads).
        node = await bus.introspect("org.freedesktop.DBus", "/org/freedesktop/DBus")
        dbus = bus.get_proxy_object("org.freedesktop.DBus", "/org/freedesktop/DBus", node)
        dbus.get_interface("org.freedesktop.DBus").on_name_owner_changed(
            lambda owner, old, new: owner == WATCHER and new and
            asyncio.ensure_future(register())
        )
        await register()
