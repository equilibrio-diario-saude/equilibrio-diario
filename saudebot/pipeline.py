"""Orquestra uma execução: pesquisa → roteiro → validação → narração → vídeo → publicação → registro."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from . import audio, media, notify, research, tiktok, validator, video, writer
from .core import (ROOT, History, QuotaExceeded, QuotaGuard, State, git_checkpoint, log,
                   load_topics, normalize_text, now_utc, record_error, sha)
from .gemini import Gemini, GeminiUnavailable

OUT = Path(os.environ.get("SAUDEBOT_OUT", ROOT / "out"))


def run(cfg: dict, day: str, slot: str, *, offline: bool = False, mode: str | None = None,
        topic_id: str | None = None) -> str:
    state, history = State(), History()
    mode = mode or cfg["publishing"]["mode"]
    attempts = int(state.slot(day, slot).get("attempts", 0)) + 1
    state.set_slot(day, slot, status="running", attempts=attempts)
    state.save()
    entry = {"ts": now_utc().isoformat(timespec="seconds"), "day": day, "slot": slot, "mode": mode}
    try:
        status = _run(cfg, state, history, entry, offline=offline, mode=mode, topic_id=topic_id)
    except QuotaExceeded as e:
        log.warning("execução suspensa por cota: %s", e)
        status = "paused_quota"
        entry["reason"] = str(e)
    except (GeminiUnavailable,) as e:
        record_error("ia", e, day=day, slot=slot)
        status = "paused_quota" if cfg["ai"].get("on_unavailable") == "pause" else "error"
        entry["reason"] = str(e)
    except Exception as e:  # noqa: BLE001
        record_error("pipeline", e, day=day, slot=slot)
        status = "error"
        entry["reason"] = str(e)[:300]
    entry["status"] = status
    history.append(entry)
    state.set_slot(day, slot, status=status)
    state.save()
    git_checkpoint(f"registro {day} {slot}: {status}")
    log.info("resultado %s %s: %s", day, slot, status)
    return status


def _run(cfg, state, history, entry, *, offline, mode, topic_id) -> str:
    day, slot = entry["day"], entry["slot"]
    if history.posts_on(day) >= int(cfg["publishing"]["max_posts_per_day"]):
        entry["reason"] = "limite diário de posts atingido"
        return "skipped"

    ai_guard = QuotaGuard(state, "gemini", per_day=cfg["ai"]["max_calls_per_day"],
                          per_run=cfg["ai"]["max_calls_per_run"])
    ai = Gemini(cfg, ai_guard)
    if not offline:
        ai_guard.check()  # pausado? sai cedo, sem gastar nada
        if not ai.available:
            raise GeminiUnavailable("GEMINI_API_KEY não configurada")

    # 1-2. pesquisa de tendências + fontes
    topics = load_topics()
    signals = [] if offline else research.fetch_signals(cfg)
    topic, topic_signals = research.choose_topic(topics, signals, history,
                                                 cfg["content"]["topic_cooldown_days"], forced=topic_id)
    entry.update(topic=topic["id"], trend_signals=topic_signals)
    if not offline:
        reviews = research.pubmed_reviews(topic.get("pubmed_query", "obesity"),
                                          cfg["trends"]["pubmed_max_results"])
        entry["pubmed"] = [r["pmid"] for r in reviews]

    # 5/8. roteiro + metadados, 9. validação (até 2 versões)
    content, issues = None, []
    for version in range(2):
        if offline:
            content = writer.write_offline(cfg, topic)
        else:
            content = writer.write_with_ai(ai, cfg, topic, topic_signals, history.recent_titles(),
                                           feedback="\n".join(issues))
        issues = validator.rule_check(cfg, topic, content, history)
        if not issues and not offline:
            ok, ai_issues = validator.ai_review(ai, topic, content, writer.facts_block(topic))
            if not ok:
                issues = ["revisão: " + i for i in ai_issues] or ["revisão reprovou sem detalhes"]
        if not issues:
            break
        log.warning("versão %d reprovada: %s", version + 1, issues)
        if offline:
            break
    if issues:
        entry.update(reason="; ".join(issues)[:500], title=content.get("screen_title") if content else None)
        return "rejected"

    script = content["script"].strip()
    caption = writer.finalize_caption(cfg, topic, content)
    entry.update(title=content["screen_title"], script_hash=sha(normalize_text(script)),
                 writer=content.get("source"), caption=caption)

    # 3-7. mídia, narração, transcrição de controle, edição — tudo em pasta temporária
    work = Path(tempfile.mkdtemp(prefix="saudebot_"))
    try:
        narration = work / "narration.wav"
        timings = audio.synthesize(cfg, script, narration, ai=None if offline else ai)
        if audio.is_silent(narration):
            raise RuntimeError("narração silenciosa")
        if cfg["transcription"]["enabled"]:
            try:
                heard = audio.transcribe(narration, cfg["transcription"]["model"])
                w = audio.wer(script, heard)
                entry["wer"] = round(w, 3)
                if w > cfg["transcription"]["max_wer"]:
                    msg = f"transcrição diverge do roteiro (WER {w:.2f})"
                    if cfg["transcription"].get("block_on_fail"):
                        raise RuntimeError(msg)
                    log.warning(msg)
            except RuntimeError:
                raise
            except Exception as e:
                log.warning("transcrição indisponível: %s", e)

        px_guard = QuotaGuard(state, "pexels", per_run=cfg["media"]["max_requests_per_run"],
                              per_month=cfg["media"]["max_requests_per_month"], reset_tz="UTC")
        clips = [] if offline else media.fetch_clips(
            cfg, topic["media_query"], work, px_guard, history.used_clips(cfg["media"]["reuse_cooldown"]))
        entry["clips"] = [c["id"] for c in clips]
        entry["credits"] = [f"{c['author']} ({c['url']})" for c in clips]

        ass = video.build_ass(cfg, timings, content["screen_title"],
                              min(audio.wav_duration(narration) + 1.2, cfg["video"]["max_seconds"]))
        final = work / "final.mp4"
        video.render(cfg, work, narration, clips, ass, final)
        info = video.probe(final)
        entry["video"] = {k: info[k] for k in ("width", "height", "duration", "size")}
        problems = video.check_output(cfg, info)
        if problems:
            raise RuntimeError("vídeo fora do padrão: " + ", ".join(problems))
        entry["video_sha"] = _file_sha(final)

        # 10. entrega/publicação
        return _deliver(cfg, state, entry, final, caption, mode)
    finally:
        shutil.rmtree(work, ignore_errors=True)  # 11. remove temporários
        log.info("temporários removidos")


def _deliver(cfg, state, entry, final: Path, caption: str, mode: str) -> str:
    day, slot = entry["day"], entry["slot"]
    if mode == "off":
        return "validated"
    if mode in ("inbox", "direct") and not tiktok.has_credentials():
        fb = cfg["publishing"].get("fallback_without_tiktok", "artifact")
        log.warning("credenciais do TikTok ausentes: entregando no modo '%s'", fb)
        entry["mode"] = mode = fb
        if mode == "off":
            return "validated"
    if mode == "artifact":
        OUT.mkdir(parents=True, exist_ok=True)
        name = f"{day}_{slot.replace(':', '')}_{entry['topic']}"
        shutil.copy(final, OUT / f"{name}.mp4")
        (OUT / f"{name}.txt").write_text(caption, encoding="utf-8")
        return "delivered"
    # trava anti-duplicação: marca "publishing" e salva no repositório ANTES do envio.
    state.set_slot(day, slot, status="publishing", video_sha=entry["video_sha"])
    state.save()
    git_checkpoint(f"publicando {day} {slot}")
    try:
        res = tiktok.publish(cfg, final, caption, mode)
    except tiktok.PendingDraftsFull as e:
        # 5 rascunhos sem publicar: não insiste, espera você publicar os pendentes
        entry["reason"] = str(e)
        notify.issue(cfg, f"⚠️ Rascunhos acumulados ({day} {slot})",
                     "O TikTok aceita no máximo 5 rascunhos sem publicar em 24 h. "
                     "Abra o app do TikTok e publique (ou apague) os rascunhos pendentes.")
        return "skipped"
    entry.update(res)
    if mode == "inbox":
        notify.draft_ready(cfg, entry, caption)
    return "published"


def _file_sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()[:16]


def status_report() -> str:
    state, history = State(), History()
    last = history.items[-10:]
    return json.dumps({"pauses": state.d["pauses"], "usage": dict(list(state.d["usage"].items())[-3:]),
                       "last_runs": [{k: i.get(k) for k in ("ts", "slot", "topic", "status", "reason")}
                                     for i in last]}, ensure_ascii=False, indent=2)
