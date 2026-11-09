"""Readable Markdown transcripts of Nova's conversations: one file per conversation in history/."""

import time
from collections import Counter
from pathlib import Path


def now() -> str:
    return time.strftime("%H:%M")


class Transcript:
    """Each line is appended as it happens, so a crash loses nothing. The file is created on
    the first line (named by that time); a new conversation starts a new file, the old one
    stays as the archive."""

    def __init__(self, folder: Path, name: str, user: str, file: str | None = None):
        self.folder, self.ai, self.user = folder, name, user
        self.file = Path(file).name if file else None  # kept across self-restarts

    def _write(self, line: str, create: bool = True):
        try:
            if not self.file:
                if not create:
                    return
                self.folder.mkdir(parents=True, exist_ok=True)
                self.file = time.strftime("%Y-%m-%d_%H%M.md")
                stamp, i = time.strftime("%Y-%m-%d_%H%M%S"), 2
                while (self.folder / self.file).exists():  # same minute: add the seconds
                    self.file, i = f"{stamp}.md" if i == 2 else f"{stamp}-{i}.md", i + 1
                line = (f"# {self.ai} and {self.user}, {time.strftime('%Y-%m-%d %H:%M')}"
                        f"\n\n{line}")
            with open(self.folder / self.file, "a") as f:
                f.write(line + "\n\n")
        except OSError as e:
            print("history:", repr(e), flush=True)

    def said(self, text: str):
        self._write(f"**{now()} {self.user}:** {text.strip()}")

    def system(self, text: str):
        """System turns (restart notes, greetings): only their first line, marked."""
        first = text.strip().splitlines()[0].removeprefix("[system]").strip()
        self._write(f"_{now()} system: {first[:100]}{'…' if len(first) > 100 else ''}_")

    def reply(self, text: str, tools: list[str], end: str = ""):
        text = " ".join(text.split())
        extra = ", ".join(f"{t} ×{n}" if n > 1 else t for t, n in Counter(tools).items())
        notes = [n for n in (extra and f"tools: {extra}", end) if n]
        if text or extra:  # a turn cut off before she said anything is left out
            self._write(f"**{now()} {self.ai}:** {text}"
                        + (f" _({'; '.join(notes)})_" if notes else ""))

    def stop(self, why: str, session: str | None = None):
        """A closing note (never starts a file); Nova keeps the same file until new()."""
        self._write(f"_{now()} {why}" + (f" (Claude session {session})" if session else "")
                    + "_", create=False)

    def new(self, session: str | None = None):
        """New conversation: close this file, the next line starts a new one."""
        self.stop("conversation ended", session)
        self.file = None
