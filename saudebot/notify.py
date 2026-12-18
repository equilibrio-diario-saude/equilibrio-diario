"""Avisos no celular via Issues do GitHub (grátis; o app GitHub envia notificação push).
O rascunho do TikTok chega sem legenda (a API de rascunho não aceita texto), então o aviso traz
a legenda pronta para copiar e colar."""
from __future__ import annotations

import datetime as dt
import os

import requests

from .core import log, now_utc

API = "https://api.github.com"
LABEL = "rascunho-tiktok"


def _ctx():
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo):
        return None
    return repo, {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}


def issue(cfg: dict, title: str, body: str, labels: list[str] | None = None) -> None:
    if not cfg["publishing"].get("notify_issue", True):
        return
    ctx = _ctx()
    if not ctx:
        log.info("aviso (sem GitHub): %s", title)
        return
    repo, h = ctx
    try:
        r = requests.post(f"{API}/repos/{repo}/issues", headers=h, timeout=30,
                          json={"title": title, "body": body, "labels": labels or []})
        r.raise_for_status()
    except Exception as e:  # aviso nunca derruba a publicação
        log.warning("não foi possível criar o aviso: %s", e)


def draft_ready(cfg: dict, entry: dict, caption: str) -> None:
    body = (
        "Um novo vídeo chegou como **rascunho** na sua caixa de entrada do TikTok.\n\n"
        "1. Abra o TikTok e toque na notificação do rascunho.\n"
        "2. Copie a legenda abaixo e cole na descrição.\n"
        "3. Em *Mais opções*, ative **Conteúdo gerado por IA**.\n"
        "4. Toque em **Publicar** e feche este aviso.\n\n"
        f"```\n{caption}\n```\n\n"
        f"Tema: `{entry.get('topic')}` · horário {entry.get('day')} {entry.get('slot')}"
    )
    issue(cfg, f"📲 Publicar: {entry.get('title')}", body, [LABEL])
    close_old(days=3)


def close_old(days: int) -> None:
    """Fecha avisos antigos para não acumular."""
    ctx = _ctx()
    if not ctx:
        return
    repo, h = ctx
    try:
        r = requests.get(f"{API}/repos/{repo}/issues", headers=h, timeout=30,
                         params={"labels": LABEL, "state": "open", "per_page": 50})
        r.raise_for_status()
        limit = now_utc() - dt.timedelta(days=days)
        for it in r.json():
            created = dt.datetime.fromisoformat(it["created_at"].replace("Z", "+00:00"))
            if created < limit:
                requests.patch(f"{API}/repos/{repo}/issues/{it['number']}", headers=h, timeout=30,
                               json={"state": "closed", "state_reason": "not_planned"})
    except Exception as e:
        log.warning("limpeza de avisos falhou: %s", e)
