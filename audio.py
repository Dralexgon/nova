"""Nova's ears (mic + Whisper) and mouth (Kokoro + metered playback)."""

import re
import threading
from collections import deque

import numpy as np
import sounddevice as sd

MIC_SR = 16000
TTS_SR = 24000
N_BANDS = 32


def bands_of(block: np.ndarray, sr: int) -> list[float]:
    """Log-spaced spectrum bands (0..1) of one audio block, for the visuals."""
    if block is None or len(block) < 64:
        return [0.0] * N_BANDS
    spec = np.abs(np.fft.rfft(block * np.hanning(len(block))))
    freqs = np.fft.rfftfreq(len(block), 1 / sr)
    edges = np.geomspace(80, min(8000, sr / 2), N_BANDS + 1)
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        sel = spec[(freqs >= lo) & (freqs < hi)]
        v = float(sel.mean()) if sel.size else 0.0
        out.append(min(1.0, np.log1p(v * 4) / 3))
    return out


class Mic:
    def __init__(self):
        self.frames: list[np.ndarray] = []
        self.stream = None
        self.last = None

    def _cb(self, indata, frames, t, status):
        block = indata[:, 0].copy()
        self.frames.append(block)
        self.last = block

    def start(self):
        self.frames, self.last = [], None
        self.stream = sd.InputStream(
            samplerate=MIC_SR, channels=1, dtype="float32", blocksize=1024, callback=self._cb
        )
        self.stream.start()

    def stop(self) -> np.ndarray:
        if self.stream:
            self.stream.stop()
            self.stream.close()
            self.stream = None
        self.last = None
        return np.concatenate(self.frames) if self.frames else np.zeros(0, np.float32)

    def snapshot(self, max_s: float = 30) -> np.ndarray:
        """The audio recorded so far (last max_s seconds), while still recording."""
        frames = list(self.frames)
        if not frames:
            return np.zeros(0, np.float32)
        return np.concatenate(frames)[-int(MIC_SR * max_s):]

    def meter(self):
        b = self.last
        level = float(np.sqrt(np.mean(b**2))) * 6 if b is not None else 0.0
        return min(1.0, level), bands_of(b, MIC_SR)


class Player:
    """Always-open output stream fed from a queue, so we can meter what plays."""

    def __init__(self):
        self.q: deque[tuple[np.ndarray, str]] = deque()
        self.cur = None
        self.cur_text = ""
        self.said: list[str] = []  # text of the chunks fully played this turn
        self.pos = 0
        self.last = None
        self.lock = threading.Lock()
        self.stream = sd.OutputStream(
            samplerate=TTS_SR, channels=1, dtype="float32", blocksize=1024, callback=self._cb
        )
        self.stream.start()

    def _cb(self, out, frames, t, status):
        out.fill(0)
        i = 0
        with self.lock:
            while i < frames:
                if self.cur is None:
                    if not self.q:
                        break
                    (self.cur, self.cur_text), self.pos = self.q.popleft(), 0
                n = min(frames - i, len(self.cur) - self.pos)
                out[i : i + n, 0] = self.cur[self.pos : self.pos + n]
                i += n
                self.pos += n
                if self.pos >= len(self.cur):
                    if self.cur_text:
                        self.said.append(self.cur_text)
                    self.cur, self.cur_text = None, ""
        self.last = out[:, 0].copy() if i else None

    def enqueue(self, samples: np.ndarray, text: str = ""):
        with self.lock:
            self.q.append((samples.astype(np.float32), text))

    def clear(self):
        """Stop playing; keep the part of the current sentence that was already said."""
        with self.lock:
            if self.cur is not None and self.cur_text:
                part = reveal(self.cur_text, self.pos / len(self.cur))
                if part:
                    self.said.append(part + "…")
            self.q.clear()
            self.cur, self.cur_text = None, ""

    def reset_transcript(self):
        with self.lock:
            self.said = []

    def transcript(self) -> str:
        """What has been said out loud so far this turn, word by word with the audio."""
        with self.lock:
            parts = list(self.said)
            if self.cur is not None and self.cur_text:
                part = reveal(self.cur_text, self.pos / len(self.cur))
                if part:
                    parts.append(part)
        return " ".join(parts)

    @property
    def busy(self) -> bool:
        return self.cur is not None or bool(self.q)

    def meter(self):
        b = self.last
        level = float(np.sqrt(np.mean(b**2))) * 4 if b is not None else 0.0
        return min(1.0, level), bands_of(b, TTS_SR)


class Ears:
    def __init__(self, model: str, language: str, draft_model: str | None = None):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(model, device="cpu", compute_type="int8")
        # a smaller, faster model for the live draft shown while the user talks
        self.drafter = (WhisperModel(draft_model, device="cpu", compute_type="int8")
                        if draft_model else None)
        self.language = None if language == "auto" else language

    def draft(self, audio: np.ndarray) -> str:
        if self.drafter is None or audio.size < MIC_SR * 0.5:
            return ""
        segs, _ = self.drafter.transcribe(
            audio, language=self.language, beam_size=1, vad_filter=True,
            condition_on_previous_text=False, without_timestamps=True)
        return " ".join(s.text for s in segs).strip()

    def transcribe(self, audio: np.ndarray) -> tuple[str, str]:
        if audio.size < MIC_SR * 0.3:
            return "", self.language or "en"
        segs, info = self.model.transcribe(audio, vad_filter=True, language=self.language)
        text = " ".join(s.text for s in segs).strip()
        return text, info.language


class Mouth:
    def __init__(self, base, voices: dict):
        from kokoro_onnx import Kokoro

        self.kokoro = Kokoro(
            str(base / "models" / "kokoro-v1.0.onnx"), str(base / "models" / "voices-v1.0.bin")
        )
        self.voices = voices

    def synth(self, text: str, lang: str) -> np.ndarray:
        v = self.voices.get(lang, self.voices["en"])
        samples, _ = self.kokoro.create(
            text, voice=v["voice"], speed=v.get("speed", 1.0), lang=v["lang"]
        )
        return samples


def reveal(text: str, frac: float) -> str:
    """The first frac of text, cut at a word boundary (speech progress -> subtitle)."""
    if frac >= 1:
        return text
    n = int(len(text) * max(0.0, frac))
    if n <= 0:
        return ""
    end = text.find(" ", n)
    return text if end < 0 else text[:end]


def speakable(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[*_`#>~]|\[|\]\([^)]*\)", "", text)
    text = re.sub(r"https?://\S+", "a link", text)
    return re.sub(r"\s+", " ", text).strip()
