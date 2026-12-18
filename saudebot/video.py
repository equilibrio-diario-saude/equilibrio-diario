"""Legendas profissionais (ASS) e montagem vertical 1080x1920 com FFmpeg."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .core import log


def _ts(t: float) -> str:
    t = max(t, 0)
    h, m, s = int(t // 3600), int(t % 3600 // 60), t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def build_ass(cfg: dict, timings: list[tuple[str, float, float]], title: str, total: float) -> str:
    v, s = cfg["video"], cfg["subtitles"]
    W, H = v["width"], v["height"]
    font, size, n = s["font"], int(s["size"]), int(s["words_per_chunk"])
    disclaimer = f"{cfg['content']['disclaimer']}  {v.get('brand_handle', '')}".strip()
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,1,0,0,0,100,100,1,0,1,6,2,5,90,90,0,1
Style: Title,{font},70,&H00101010,&H00101010,&H0000D7FF,&H0000D7FF,1,0,0,0,100,100,0,0,3,22,0,8,80,80,250,1
Style: Note,{s.get('fallback_font', 'DejaVu Sans')},34,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,0,0,3,10,0,2,60,60,70,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = [f"Dialogue: 2,{_ts(0)},{_ts(min(4.0, total))},Title,,0,0,0,,{{\\fad(150,250)}}{_esc(title)}",
          f"Dialogue: 1,{_ts(0)},{_ts(total)},Note,,0,0,0,,{_esc(disclaimer)}"]
    for sentence, start, end in timings:
        words = sentence.split()
        chunks = [" ".join(words[i:i + n]) for i in range(0, len(words), n)]
        weights = [len(c) + 2 for c in chunks]
        tot, t = sum(weights), start
        for c, w in zip(chunks, weights):
            d = (end - start) * w / tot
            txt = _esc(c.upper() if s.get("uppercase") else c)
            # posição: centro-baixo (y = 62% da tela), leve "pop" na entrada
            ev.append(f"Dialogue: 0,{_ts(t)},{_ts(t + d)},Cap,,0,0,0,,"
                      f"{{\\pos({W // 2},{int(H * 0.62)})\\fscx85\\fscy85\\t(0,90,\\fscx100\\fscy100)}}{txt}")
            t += d
    return head + "\n".join(ev) + "\n"


def render(cfg: dict, workdir: Path, narration: Path, clips: list[dict], ass_text: str,
           out: Path) -> None:
    v = cfg["video"]
    W, H, fps = v["width"], v["height"], v["fps"]
    from .audio import wav_duration
    total = min(wav_duration(narration) + 1.2, float(v["max_seconds"]))
    (workdir / "subs.ass").write_text(ass_text, encoding="utf-8")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    filters = []
    if clips:
        seg = total / len(clips)
        for i, c in enumerate(clips):
            cmd += ["-stream_loop", "-1", "-t", f"{seg + 0.5:.2f}", "-i", c["path"].name]
            filters.append(
                f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={fps},"
                f"setsar=1,eq=brightness=-0.07:saturation=0.92,trim=duration={seg:.3f},setpts=PTS-STARTPTS[v{i}]")
        filters.append("".join(f"[v{i}]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=0[bg]")
        a_idx = len(clips)
    else:
        cmd += ["-f", "lavfi", "-i",
                f"gradients=s={W}x{H}:r={fps}:c0=0x0b3d3a:c1=0x1e3a5f:nb_colors=2:speed=0.008:d={total:.2f}"]
        filters.append("[0:v]setsar=1[bg]")
        a_idx = 1
    cmd += ["-i", narration.name]
    filters.append("[bg]subtitles=subs.ass[vout]")
    filters.append(f"[{a_idx}:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=44100,apad[aout]")
    cmd += ["-filter_complex", ";".join(filters), "-map", "[vout]", "-map", "[aout]",
            "-t", f"{total:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(v["crf"]),
            "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(fps),
            "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart", str(out.resolve())]
    log.info("renderizando %.1fs com %d clipes", total, len(clips))
    res = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg falhou: {res.stderr[-1500:]}")


def probe(path: Path) -> dict:
    res = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
                          "-show_format", str(path)], capture_output=True, text=True, check=True)
    d = json.loads(res.stdout)
    vs = next(s for s in d["streams"] if s["codec_type"] == "video")
    has_audio = any(s["codec_type"] == "audio" for s in d["streams"])
    return {"width": vs["width"], "height": vs["height"], "codec": vs["codec_name"],
            "duration": float(d["format"]["duration"]), "size": int(d["format"]["size"]),
            "audio": has_audio}


def check_output(cfg: dict, info: dict) -> list[str]:
    v, issues = cfg["video"], []
    if (info["width"], info["height"]) != (v["width"], v["height"]):
        issues.append(f"resolução {info['width']}x{info['height']}")
    if not (5 <= info["duration"] <= min(v["max_seconds"], 180) + 1):
        issues.append(f"duração {info['duration']:.1f}s")
    if not info["audio"]:
        issues.append("sem áudio")
    if info["codec"] != "h264":
        issues.append(f"codec {info['codec']}")
    if info["size"] > 60 * 1024 * 1024:
        issues.append("arquivo maior que 60 MB")
    return issues
