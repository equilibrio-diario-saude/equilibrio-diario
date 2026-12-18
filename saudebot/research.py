"""Pesquisa diária: tendências no Brasil (RSS) + evidências no PubMed, e escolha do tema."""
from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET

import requests

from .core import History, log, normalize_text, now_utc

UA = {"User-Agent": "saudebot/1.0 (educational content pipeline)"}


def fetch_signals(cfg: dict) -> list[dict]:
    """Títulos recentes de feeds RSS. Falhas são toleradas (tendência é só um sinal)."""
    out = []
    for feed in cfg["trends"]["feeds"]:
        try:
            r = requests.get(feed["url"], headers=UA, timeout=20)
            r.raise_for_status()
            root = ET.fromstring(r.content)
            for item in root.iter("item"):
                title = (item.findtext("title") or "").strip()
                if title:
                    out.append({"feed": feed["name"], "title": title})
                if len(out) > 400:
                    break
        except Exception as e:
            log.warning("feed %s indisponível: %s", feed["name"], e)
    log.info("sinais de tendência coletados: %d", len(out))
    return out


def score_topics(topics: list[dict], signals: list[dict]) -> dict[str, list[str]]:
    hits: dict[str, list[str]] = {t["id"]: [] for t in topics}
    norm_signals = [(normalize_text(s["title"]), s["title"]) for s in signals]
    for t in topics:
        kws = [normalize_text(k) for k in t.get("keywords_pt", [])]
        for norm, raw in norm_signals:
            if any(f" {k} " in f" {norm} " for k in kws if k):
                hits[t["id"]].append(raw)
    return hits


def choose_topic(topics: list[dict], signals: list[dict], history: History, cooldown_days: int,
                 forced: str | None = None) -> tuple[dict, list[str]]:
    if forced:
        t = next(t for t in topics if t["id"] == forced)
        return t, []
    hits = score_topics(topics, signals)
    now = now_utc()
    candidates = []
    for t in topics:
        last = history.topic_last_used(t["id"])
        age_days = (now - last).days if last else 10_000
        if age_days < cooldown_days:
            continue
        # prioridade: tema em alta, depois o tema há mais tempo sem uso
        candidates.append((len(hits[t["id"]]), age_days, t["id"], t))
    if not candidates:  # todos em cooldown: usa o mais antigo
        candidates = [(0, (now - (history.topic_last_used(t["id"]) or now)).days, t["id"], t) for t in topics]
    candidates.sort(key=lambda c: (c[0] > 0, c[0], c[1]), reverse=True)
    chosen = candidates[0][3]
    log.info("tema escolhido: %s (sinais: %d)", chosen["id"], len(hits.get(chosen["id"], [])))
    return chosen, hits.get(chosen["id"], [])[:5]


def pubmed_reviews(query: str, max_results: int = 5) -> list[dict]:
    """Revisões sistemáticas recentes no PubMed (API pública NCBI, sem custo)."""
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    try:
        r = requests.get(f"{base}/esearch.fcgi", headers=UA, timeout=20, params={
            "db": "pubmed", "retmode": "json", "retmax": max_results, "sort": "date",
            "term": f"({query}) AND (systematic review[pt] OR meta-analysis[pt])",
        })
        r.raise_for_status()
        ids = r.json()["esearchresult"]["idlist"]
        if not ids:
            return []
        s = requests.get(f"{base}/esummary.fcgi", headers=UA, timeout=20,
                         params={"db": "pubmed", "retmode": "json", "id": ",".join(ids)})
        s.raise_for_status()
        res = s.json()["result"]
        return [{"pmid": i, "title": res[i].get("title", ""), "year": res[i].get("pubdate", "")[:4],
                 "url": f"https://pubmed.ncbi.nlm.nih.gov/{i}/"} for i in ids if i in res]
    except Exception as e:
        log.warning("PubMed indisponível: %s", e)
        return []


def today_iso() -> str:
    return dt.date.today().isoformat()
