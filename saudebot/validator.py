"""Validação em duas camadas: regras determinísticas (sempre) + revisão médica/política por IA.
Na dúvida, reprova: um vídeo não publicado é melhor que um vídeo enganoso."""
from __future__ import annotations

import re

from .core import History, normalize_text, sha
from .gemini import Gemini

# padrões proibidos (aplicados ao texto normalizado, sem acentos)
BANNED = {
    "promessa de resultado": r"\bgarant\w*|\bmilagr\w*|\binfalivel|\bsem esforco|\bdefinitiv\w* para emagrecer",
    "meta de quilos": r"\b(perca|perder|eliminar|elimine|emagre\w*|secar|seque)\b[^.]{0,30}\b\d+\s*(kg|quilos?)",
    "prazo de emagrecimento": r"\d+\s*(kg|quilos?)\s*(em|por)\s*\d+\s*(dias?|semanas?|mes(es)?)",
    "cura": r"\bcura(r|m)?\b",
    "antes e depois": r"antes e depois",
    "comercial": r"\b(compre|comprar|compra|a venda|frete|cupom|desconto|whatsapp|pix|link na bio|chama no direct|encomende|peca ja)\b",
    "medicamento de marca": r"\b(ozempic|wegovy|mounjaro|zepbound|saxenda|rybelsus|semaglutida|tirzepatida|liraglutida|sibutramina|orlistate|orlistat|victoza)\b",
    "jejum extremo": r"\b(jejum de \d{2,} horas|pular todas as refeicoes|so agua por)",
    "linguagem ofensiva": r"\b(baleia|gordo nojento|gorda nojenta|vergonha do corpo)\b",
    "seca barriga": r"\bseca(r)? barriga|gordura localizada em \d",
}
ALLOWED_IN_TOPIC = {"detox_mito": {"promessa de resultado"}}

REVIEW_SYSTEM = """Você é revisor(a) médico(a) e de conformidade de conteúdo de saúde para o TikTok no Brasil.
Avalie com rigor. Reprove se houver: informação não sustentada pelos FATOS, exagero, promessa de emagrecimento,
incentivo a dietas extremas, jejum prolongado, uso de remédios sem prescrição, nome comercial de medicamento,
venda/captação de pedidos, linguagem que estigmatize corpos, conteúdo dirigido a menores sobre perda de peso,
ou violação das Diretrizes da Comunidade do TikTok (desinformação médica, produtos de emagrecimento).
Responda apenas JSON: {"approved": true|false, "issues": ["..."], "risk": "baixo|medio|alto"}"""


def rule_check(cfg: dict, topic: dict, content: dict, history: History) -> list[str]:
    issues: list[str] = []
    c = cfg["content"]
    script = content.get("script", "").strip()
    title = content.get("screen_title", "").strip()
    caption = content.get("caption", "").strip()
    tags = content.get("hashtags", [])
    words = len(script.split())
    if not (c["script_min_words"] <= words <= c["script_max_words"]):
        issues.append(f"roteiro com {words} palavras (aceito {c['script_min_words']}-{c['script_max_words']})")
    if not title or len(title) > 60:
        issues.append("título de tela ausente ou longo demais")
    if len(caption) > 400:
        issues.append("legenda longa demais")
    if not (2 <= len(tags) <= 8):
        issues.append("quantidade de hashtags fora de 2-8")
    allowed = ALLOWED_IN_TOPIC.get(topic["id"], set())
    full = normalize_text(" ".join([script, title, caption, " ".join(tags)]))
    for name, pat in BANNED.items():
        if name not in allowed and re.search(pat, full):
            issues.append(f"padrão proibido: {name}")
    # todo número citado precisa existir nos fatos (barreira contra números inventados)
    fact_text = " ".join(f["text"] for f in topic["facts"]) + " " + topic["title"]
    fact_nums = set(re.findall(r"\d+(?:[.,]\d+)?", fact_text))
    for n in re.findall(r"\d+(?:[.,]\d+)?", script + " " + title + " " + caption):
        if n not in fact_nums:
            issues.append(f"número {n} não aparece nos fatos de referência")
    fact_ids = {f["id"] for f in topic["facts"]}
    claims = content.get("claims") or []
    if not claims:
        issues.append("sem lista de afirmações (claims)")
    for cl in claims:
        if cl.get("fact_id") not in fact_ids:
            issues.append(f"afirmação sem fato correspondente: {cl.get('text', '')[:60]}")
    if history.has_script(sha(normalize_text(script))):
        issues.append("roteiro idêntico a um já usado")
    if normalize_text(title) in {normalize_text(t) for t in history.recent_titles()}:
        issues.append("título repetido")
    return issues


def ai_review(ai: Gemini, topic: dict, content: dict, facts_block: str) -> tuple[bool, list[str]]:
    prompt = (f"FATOS DE REFERÊNCIA:\n{facts_block}\n\nCONTEÚDO A REVISAR:\n"
              f"Título: {content.get('screen_title')}\nRoteiro: {content.get('script')}\n"
              f"Legenda: {content.get('caption')}\nHashtags: {' '.join(content.get('hashtags', []))}")
    res = ai.generate_json(REVIEW_SYSTEM, prompt)
    approved = bool(res.get("approved")) and res.get("risk", "alto") != "alto"
    return approved, [str(i) for i in res.get("issues", [])]
