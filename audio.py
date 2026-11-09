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

    def meter(self):
        b = self.last
        level = float(np.sqrt(np.mean(b**2))) * 6 if b is not None else 0.0
        return min(1.0, level), bands_of(b, MIC_SR)


class Player:
    """Always-open output stream fed from a queue, so we can meter what plays."""

    def __init__(self):
        self.q: deque[np.ndarray] = deque()
        self.cur = None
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
                    self.cur, self.pos = self.q.popleft(), 0
                n = min(frames - i, len(self.cur) - self.pos)
                out[i : i + n, 0] = self.cur[self.pos : self.pos + n]
                i += n
                self.pos += n
                if self.pos >= len(self.cur):
                    self.cur = None
        self.last = out[:, 0].copy() if i else None

    def enqueue(self, samples: np.ndarray):
        with self.lock:
            self.q.append(samples.astype(np.float32))

    def clear(self):
        with self.lock:
            self.q.clear()
            self.cur = None

    @property
    def busy(self) -> bool:
        return self.cur is not None or bool(self.q)

    def meter(self):
        b = self.last
        level = float(np.sqrt(np.mean(b**2))) * 4 if b is not None else 0.0
        return min(1.0, level), bands_of(b, TTS_SR)


class Ears:
    def __init__(self, model: str, language: str):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(model, device="cpu", compute_type="int8")
        self.language = None if language == "auto" else language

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


def speakable(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[*_`#>~]|\[|\]\([^)]*\)", "", text)
    text = re.sub(r"https?://\S+", "a link", text)
    return re.sub(r"\s+", " ", text).strip()
