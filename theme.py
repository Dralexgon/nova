"""Nova's colours from the desktop colour scheme (Caelestia's scheme.json).

The faces glow on a dark backdrop, so the M3 "fixed" tones are used: they are the same
in light and dark mode (bright accents, a very dark tinted backdrop). Without a scheme
file the faces keep their own built-in colours.
"""

import json
import os
from pathlib import Path

STATE_HOME = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
SCHEME = STATE_HOME / "caelestia" / "scheme.json"

# Nova role -> scheme colours to try, in order
ROLES = {
    "idle":      ["primaryFixedDim", "primary"],
    "speaking":  ["primaryFixed", "primary"],
    "listening": ["yellow", "tertiaryFixedDim", "tertiary"],
    "thinking":  ["tertiaryFixedDim", "tertiary"],
    "working":   ["green", "secondaryFixedDim", "secondary"],
    "bg":        ["onPrimaryFixed", "surfaceContainerLowest", "background"],
    "text":      ["primaryFixed", "onSurface"],
    "dim":       ["onSurfaceVariant", "outline"],
}


def load(path: Path = SCHEME) -> dict | None:
    """The faces' palette as {role: "#rrggbb"}, or None if there is no usable scheme."""
    try:
        data = json.loads(path.read_text())
        colours = data["colours"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    out = {}
    for role, keys in ROLES.items():
        for k in keys:
            v = colours.get(k)
            if isinstance(v, str) and len(v.lstrip("#")) == 6:
                out[role] = "#" + v.lstrip("#").lower()
                break
    if "idle" not in out:
        return None
    # the scheme's error colour is only light enough on a dark scheme
    if data.get("mode") != "light" and isinstance(colours.get("error"), str):
        out["err"] = "#" + colours["error"].lstrip("#").lower()
    out["name"] = str(data.get("name", ""))
    return out


class Watcher:
    """Polls the scheme file (cheap stat) and reports a new palette when it changes."""

    def __init__(self, path: Path = SCHEME):
        self.path = path
        self.stamp = None
        self.palette = load(path)

    def poll(self) -> dict | None:
        """The new palette if the file changed, else None. Clears to {} if the file goes away."""
        try:
            st = self.path.stat()
            stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            stamp = None
        if stamp == self.stamp:
            return None
        palette = load(self.path) if stamp else None
        if palette is None and stamp:
            return None  # half-written file: keep the old palette, retry next poll
        self.stamp = stamp
        if palette == self.palette:
            return None
        self.palette = palette
        return palette or {}
