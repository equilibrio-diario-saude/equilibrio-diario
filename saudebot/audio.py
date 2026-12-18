"""Narração (Piper local ou Gemini TTS) e transcrição de controle (faster-whisper)."""
from __future__ import annotations

import os
import re
import wave
from array import array
from pathlib import Path

import requests

from .core import log, normalize_text

PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
CACHE = Path(os.environ.get("SAUDEBOT_CACHE", Path.home() / ".cache" / "saudebot"))


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _piper_model(voice: str) -> Path:
    lang, rest = voice.split("-", 1)           # pt_BR, faber-medium
    name, quality = rest.rsplit("-", 1)
    family = lang.split("_")[0]
    d = CACHE / "piper"
    d.mkdir(parents=True, exist_ok=True)
    onnx = d / f"{voice}.onnx"
    for suffix in (".onnx", ".onnx.json"):
        target = d / f"{voice}{suffix}"
        if not target.exists():
            url = f"{PIPER_BASE}/{family}/{lang}/{name}/{quality}/{voice}{suffix}"
            log.info("baixando voz %s", url)
            r = requests.get(url, timeout=120)
            r.raise_for_status()
            target.write_bytes(r.content)
    return onnx


def _piper_sentence(voice_obj, text: str, length_scale: float) -> tuple[bytes, int]:
    """Compatível com piper-tts >= 1.3 (synthesize -> AudioChunk)."""
    try:
        from piper_tts import SynthesisConfig  # type: ignore
    except ImportError:
        from piper import SynthesisConfig  # type: ignore
    syn = SynthesisConfig(length_scale=length_scale)
    pcm = b"".join(ch.audio_int16_bytes for ch in voice_obj.synthesize(text, syn_config=syn))
    return pcm, voice_obj.config.sample_rate


def synthesize(cfg: dict, script: str, out_wav: Path, ai=None) -> list[tuple[str, float, float]]:
    """Gera a narração e devolve [(frase, início, fim)] para as legendas."""
    tcfg = cfg["tts"]
    sentences = split_sentences(script)
    pause = float(tcfg.get("sentence_pause_seconds", 0.18))
    if tcfg["engine"] == "gemini" and ai is not None and ai.available:
        try:
            pcm, rate = ai.tts(script, tcfg["gemini_model"], tcfg["gemini_voice"])
            _write_wav(out_wav, pcm, rate)
            return _proportional(sentences, len(pcm) / 2 / rate)
        except Exception as e:
            log.warning("Gemini TTS falhou (%s); usando Piper", e)
    try:
        from piper_tts import PiperVoice  # type: ignore
    except ImportError:
        from piper import PiperVoice  # type: ignore
    voice = PiperVoice.load(str(_piper_model(tcfg["piper_voice"])))
    chunks, timings, t = [], [], 0.0
    rate = voice.config.sample_rate
    silence = b"\x00\x00" * int(rate * pause)
    for s in sentences:
        pcm, rate = _piper_sentence(voice, s, float(tcfg.get("piper_length_scale", 1.0)))
        dur = len(pcm) / 2 / rate
        timings.append((s, t, t + dur))
        chunks += [pcm, silence]
        t += dur + pause
    _write_wav(out_wav, b"".join(chunks), rate)
    return timings


def _proportional(sentences: list[str], total: float) -> list[tuple[str, float, float]]:
    weights = [max(len(s), 1) for s in sentences]
    tot, t, out = sum(weights), 0.0, []
    for s, w in zip(sentences, weights):
        d = total * w / tot
        out.append((s, t, t + d))
        t += d
    return out


def _write_wav(path: Path, pcm: bytes, rate: int) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        return wf.getnframes() / wf.getframerate()


def is_silent(path: Path) -> bool:
    with wave.open(str(path), "rb") as wf:
        a = array("h", wf.readframes(wf.getnframes()))
    return not a or max(abs(x) for x in a[:: max(1, len(a) // 20000)]) < 200


# ---------------------------------------------------------------- transcrição
def transcribe(path: Path, model: str = "tiny") -> str:
    from faster_whisper import WhisperModel  # type: ignore
    m = WhisperModel(model, device="cpu", compute_type="int8", download_root=str(CACHE / "whisper"))
    import numpy as np
    with wave.open(str(path), "rb") as wf:  # decodifica aqui: evita incompatibilidades do PyAV
        rate = wf.getframerate()
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    n = int(len(pcm) * 16000 / rate)
    samples = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    segments, _ = m.transcribe(samples, language="pt", beam_size=1, vad_filter=False)
    return " ".join(s.text for s in segments)


def wer(reference: str, hypothesis: str) -> float:
    r, h = normalize_text(reference).split(), normalize_text(hypothesis).split()
    if not r:
        return 1.0
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i] + [0] * len(h)
        for j, hw in enumerate(h, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw))
        prev = cur
    return prev[-1] / len(r)
