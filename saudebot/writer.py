"""Geração do roteiro, título, legenda e hashtags em português do Brasil."""
from __future__ import annotations

import json
import re

from .core import normalize_text
from .gemini import Gemini

SYSTEM = """Você é roteirista de vídeos curtos de EDUCAÇÃO EM SAÚDE para o TikTok no Brasil.
Regras obrigatórias:
- Escreva em português do Brasil, linguagem simples, acolhedora e sem julgamento sobre corpos.
- Use SOMENTE as informações da lista FATOS. Não acrescente números, estudos, porcentagens ou promessas que não estejam nos fatos.
- Escreva números com algarismos exatamente como aparecem nos fatos (ex.: 150, 5%, 400 gramas).
- Proibido: prometer emagrecimento, citar quantidade de quilos a perder, "garantido", "milagre", "cura", antes e depois,
  nomes comerciais de medicamentos, venda, links, cupons, pedir contato ou incentivar uso de remédio sem prescrição.
- Não faça diagnóstico nem recomendações individuais; incentive procurar profissional de saúde quando fizer sentido.
- Primeira frase = gancho curto e curioso (máximo 12 palavras). Termine com uma dica prática e segura.
- Responda apenas com JSON válido."""

PROMPT = """TEMA: {title}
FATOS (cada um com id):
{facts}

CONTEXTO DE TENDÊNCIAS NO BRASIL HOJE (apenas para escolher o ângulo, não cite como fato):
{signals}

TÍTULOS RECENTES (não repita):
{recent}
{feedback}
Gere um JSON com:
{{
  "script": "narração de {min_w} a {max_w} palavras, frases curtas",
  "screen_title": "título curto para a tela, até 45 caracteres",
  "caption": "legenda de até 220 caracteres, sem hashtags",
  "hashtags": ["#exemplo", "... de 4 a 6 hashtags relevantes em português, sem acentos"],
  "claims": [{{"text": "afirmação feita no roteiro", "fact_id": "f1"}}]
}}"""


def facts_block(topic: dict) -> str:
    return "\n".join(f"[{f['id']}] {f['text']} (Fonte: {f['source']})" for f in topic["facts"])


def write_with_ai(ai: Gemini, cfg: dict, topic: dict, signals: list[str], recent_titles: list[str],
                  feedback: str = "") -> dict:
    c = cfg["content"]
    prompt = PROMPT.format(
        title=topic["title"], facts=facts_block(topic),
        signals="\n".join(f"- {s}" for s in signals) or "- (nenhum sinal relevante)",
        recent="\n".join(f"- {t}" for t in recent_titles[-15:]) or "- (nenhum)",
        feedback=f"\nCORRIJA ESTES PROBLEMAS DA VERSÃO ANTERIOR:\n{feedback}\n" if feedback else "",
        min_w=c["script_min_words"] + 10, max_w=c["script_max_words"] - 20,
    )
    out = ai.generate_json(SYSTEM, prompt)
    out["source"] = "ai"
    return out


def write_offline(cfg: dict, topic: dict) -> dict:
    """Roteiro determinístico a partir dos fatos (sem IA). Usado em testes e no modo --offline."""
    facts = topic["facts"]
    hook = topic["title"].rstrip("?") + "?" if "?" in topic["title"] else f"{topic['title']}."
    body = " ".join(f["text"] for f in facts)
    tip = "Pequenas mudanças, feitas com constância, fazem diferença. Na dúvida, converse com um profissional de saúde."
    script = f"{hook} {body} {tip}"
    tags = ["#" + normalize_text(k).replace(" ", "") for k in topic.get("keywords_pt", [])[:3]]
    tags += ["#saudavel", "#bemestar"]
    return {
        "script": script,
        "screen_title": topic["title"][:45],
        "caption": topic["title"],
        "hashtags": tags,
        "claims": [{"text": f["text"], "fact_id": f["id"]} for f in facts],
        "source": "offline",
    }


def finalize_caption(cfg: dict, topic: dict, content: dict) -> str:
    """Legenda final: texto + fontes + aviso + hashtags (limite do TikTok: 2200 caracteres)."""
    srcs = []
    for f in topic["facts"]:
        if f["source"] not in srcs:
            srcs.append(f["source"])
    tags = []
    for t in list(content.get("hashtags", [])) + cfg["content"]["fixed_hashtags"]:
        t = "#" + re.sub(r"[^\w]", "", t.lstrip("#"))
        if len(t) > 2 and t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    text = (f"{content['caption'].strip()}\n\nFontes: {'; '.join(srcs)}.\n"
            f"{cfg['content']['disclaimer']}\n\n{' '.join(tags[:8])}")
    return text[:2100]


def dumps(content: dict) -> str:
    return json.dumps(content, ensure_ascii=False, indent=2)
