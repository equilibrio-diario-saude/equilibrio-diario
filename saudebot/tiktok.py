"""Integração OFICIAL com a TikTok Content Posting API (sem automação de navegador, sem engenharia reversa).

Limites reais (documentação oficial, dez/2026):
- App não auditado: Direct Post só em SELF_ONLY (privado) e a conta precisa estar privada.
- Auditoria: o TikTok declara inaceitável "uma ferramenta para enviar conteúdo às contas que você
  ou sua equipe gerencia" — por isso a publicação PÚBLICA automática de uma conta própria
  provavelmente não será aprovada.
- Rascunho (inbox, escopo video.upload): o vídeo chega como notificação no app e VOCÊ toca em publicar.
- Access token dura 2 h; o refresh token dura 180 dias e MUDA a cada renovação (precisa ser regravado).
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import requests

from .core import log, secret

OPEN = "https://open.tiktokapis.com"
MAX_SINGLE = 64 * 1024 * 1024
CHUNK = 10 * 1024 * 1024


class TikTokError(RuntimeError):
    pass


class PendingDraftsFull(TikTokError):
    """Já existem 5 rascunhos sem publicar nas últimas 24 h (limite oficial)."""


def has_credentials() -> bool:
    return all(secret(k) for k in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_REFRESH_TOKEN"))


def refresh_access_token() -> str:
    ck, cs, rt = secret("TIKTOK_CLIENT_KEY"), secret("TIKTOK_CLIENT_SECRET"), secret("TIKTOK_REFRESH_TOKEN")
    if not (ck and cs and rt):
        raise TikTokError("credenciais do TikTok ausentes (TIKTOK_CLIENT_KEY/SECRET/REFRESH_TOKEN)")
    r = requests.post(f"{OPEN}/v2/oauth/token/", timeout=30, data={
        "client_key": ck, "client_secret": cs, "grant_type": "refresh_token", "refresh_token": rt},
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    d = r.json()
    if r.status_code != 200 or "access_token" not in d:
        raise TikTokError(f"falha ao renovar token: {str(d)[:300]}")
    new_rt = d.get("refresh_token")
    if new_rt and new_rt != rt:
        _store_refresh_token(new_rt)
    return d["access_token"]


def _store_refresh_token(token: str) -> None:
    """O refresh token gira a cada uso: regrava o GitHub Secret imediatamente (gh CLI + PAT restrito)."""
    print(f"::add-mask::{token}")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not (repo and os.environ.get("GH_TOKEN")):
        raise TikTokError("novo refresh token recebido mas não há GH_TOKEN (SECRETS_PAT) para salvá-lo")
    res = subprocess.run(["gh", "secret", "set", "TIKTOK_REFRESH_TOKEN", "--repo", repo],
                         input=token, text=True, capture_output=True)
    if res.returncode != 0:
        raise TikTokError(f"não foi possível salvar o novo refresh token: {res.stderr[:200]}")
    log.info("refresh token do TikTok atualizado no GitHub Secrets")


def _api(token: str, path: str, body: dict) -> dict:
    for attempt in range(3):
        r = requests.post(f"{OPEN}{path}", json=body, timeout=60, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"})
        d = r.json() if r.content else {}
        code = d.get("error", {}).get("code", "")
        if r.status_code == 429 or code == "rate_limit_exceeded":
            time.sleep(15 * (attempt + 1))
            continue
        if code == "spam_risk_too_many_pending_share":
            raise PendingDraftsFull("5 rascunhos sem publicar no TikTok nas últimas 24 h")
        if code not in ("ok", ""):
            raise TikTokError(f"{path}: {code} {d.get('error', {}).get('message', '')}")
        return d.get("data", {})
    raise TikTokError(f"{path}: limite de requisições")


def creator_info(token: str) -> dict:
    return _api(token, "/v2/post/publish/creator_info/query/", {})


def _upload(upload_url: str, video: Path, size: int, chunk: int, count: int) -> None:
    with open(video, "rb") as f:
        for i in range(count):
            start = i * chunk
            end = size - 1 if i == count - 1 else start + chunk - 1
            f.seek(start)
            data = f.read(end - start + 1)
            r = requests.put(upload_url, data=data, timeout=300, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(data)),
                "Content-Range": f"bytes {start}-{end}/{size}"})
            if r.status_code not in (200, 201, 206):
                raise TikTokError(f"upload do bloco {i + 1}/{count} falhou: HTTP {r.status_code} {r.text[:200]}")


def _source_info(size: int) -> tuple[dict, int, int]:
    if size <= MAX_SINGLE:
        chunk, count = size, 1
    else:
        chunk, count = CHUNK, size // CHUNK  # regra oficial: arredonda para baixo; último bloco maior
    return {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk,
            "total_chunk_count": count}, chunk, count


def publish(cfg: dict, video: Path, caption: str, mode: str) -> dict:
    pcfg = cfg["publishing"]
    token = refresh_access_token()
    size = video.stat().st_size
    src, chunk, count = _source_info(size)
    if mode == "direct":
        info = creator_info(token)
        options = info.get("privacy_level_options", [])
        privacy = pcfg["privacy_level"]
        if privacy not in options:
            raise TikTokError(f"privacidade {privacy} não permitida para esta conta/app: {options}")
        body = {"post_info": {
            "title": caption, "privacy_level": privacy,
            "disable_comment": bool(pcfg["disable_comment"]) or bool(info.get("comment_disabled")),
            "disable_duet": bool(pcfg["disable_duet"]) or bool(info.get("duet_disabled")),
            "disable_stitch": bool(pcfg["disable_stitch"]) or bool(info.get("stitch_disabled")),
            "is_aigc": bool(pcfg.get("is_aigc", True)),
        }, "source_info": src}
        data = _api(token, "/v2/post/publish/video/init/", body)
    elif mode == "inbox":
        data = _api(token, "/v2/post/publish/inbox/video/init/", {"source_info": src})
    else:
        raise TikTokError(f"modo desconhecido {mode}")
    publish_id = data["publish_id"]
    _upload(data["upload_url"], video, size, chunk, count)
    status = wait_status(token, publish_id, int(pcfg.get("status_poll_seconds", 120)))
    return {"publish_id": publish_id, "tiktok_status": status}


def wait_status(token: str, publish_id: str, max_seconds: int) -> str:
    deadline, status = time.time() + max_seconds, "UNKNOWN"
    while time.time() < deadline:
        d = _api(token, "/v2/post/publish/status/fetch/", {"publish_id": publish_id})
        status = d.get("status", status)
        if status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
            return status
        if status == "FAILED":
            raise TikTokError(f"TikTok recusou o vídeo: {d.get('fail_reason')}")
        time.sleep(10)
    return status  # ainda processando: registrado, não reenviado
