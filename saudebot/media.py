"""Seleção de vídeos de fundo com licença de reutilização (Pexels License: uso livre, inclusive
comercial, modificação permitida). Sem chave ou sem cota, usa fundo gráfico gerado (original)."""
from __future__ import annotations

from pathlib import Path

import requests

from .core import QuotaExceeded, QuotaGuard, log, secret

API = "https://api.pexels.com/v1/videos/search"


def _best_file(video: dict) -> dict | None:
    files = [f for f in video.get("video_files", [])
             if f.get("file_type") == "video/mp4" and f.get("width") and f.get("height")
             and f["height"] > f["width"] and f["height"] >= 1280]
    if not files:
        return None
    return min(files, key=lambda f: abs(f["height"] - 1920))  # o mais próximo de 1080x1920


def fetch_clips(cfg: dict, queries: list[str], workdir: Path, guard: QuotaGuard,
                avoid: set[str]) -> list[dict]:
    mcfg = cfg["media"]
    key = secret("PEXELS_API_KEY")
    if mcfg.get("provider") != "pexels" or not key:
        log.info("sem Pexels (provider=%s, chave=%s): fundo gerado", mcfg.get("provider"), bool(key))
        return []
    wanted = int(mcfg.get("clips_per_video", 4))
    clips: list[dict] = []
    for q in queries:
        if len(clips) >= wanted:
            break
        try:
            guard.consume()
        except QuotaExceeded as e:
            log.warning("Pexels: %s", e)
            break
        try:
            r = requests.get(API, headers={"Authorization": key}, timeout=30, params={
                "query": q, "orientation": "portrait", "size": "medium", "per_page": 15})
            if r.status_code == 429:
                guard.state.pause("pexels", guard.next_reset(), "HTTP 429")
                break
            r.raise_for_status()
        except Exception as e:
            log.warning("Pexels busca '%s' falhou: %s", q, e)
            continue
        for v in r.json().get("videos", []):
            vid = f"pexels:{v['id']}"
            if vid in avoid or any(c["id"] == vid for c in clips) or v.get("duration", 0) < 4:
                continue
            f = _best_file(v)
            if not f:
                continue
            path = workdir / f"clip_{len(clips)}.mp4"
            try:
                with requests.get(f["link"], stream=True, timeout=60) as d:
                    d.raise_for_status()
                    with open(path, "wb") as out:
                        for chunk in d.iter_content(1 << 20):
                            out.write(chunk)
            except Exception as e:
                log.warning("download do clipe %s falhou: %s", vid, e)
                continue
            clips.append({"id": vid, "path": path, "author": v.get("user", {}).get("name", ""),
                          "url": v.get("url", ""), "duration": v.get("duration", 0)})
            if len(clips) >= wanted or len(clips) >= (wanted + 1) // 2 * (queries.index(q) + 1):
                break
    log.info("clipes obtidos: %d", len(clips))
    return clips
