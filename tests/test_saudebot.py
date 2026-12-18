import pytest

from saudebot import audio, tiktok, video, writer
from saudebot.core import History, QuotaExceeded, QuotaGuard, State, load_config, load_topics
from saudebot.scheduler import due_slot
from saudebot.validator import rule_check


@pytest.fixture
def cfg():
    return load_config()


@pytest.fixture
def topics():
    return {t["id"]: t for t in load_topics()}


@pytest.fixture
def tmp_state(tmp_path):
    return State(tmp_path / "state.json"), History(tmp_path / "history.jsonl")


def test_topics_have_sources(topics):
    for t in topics.values():
        assert t["facts"] and t["media_query"] and t["pubmed_query"]
        for f in t["facts"]:
            assert f["url"].startswith("https://") and f["source"]


@pytest.mark.parametrize("utc,expected", [
    ("2026-12-18T12:03:00+00:00", "09:00"),   # 09:03 em Brasília
    ("2026-12-18T14:20:00+00:00", "09:00"),   # atraso dentro da janela
    ("2026-12-18T15:00:00+00:00", None),      # 12:00 BRT: nada
    ("2026-12-18T22:02:00+00:00", "19:00"),
])
def test_due_slot(monkeypatch, cfg, tmp_state, utc, expected):
    monkeypatch.setenv("SAUDEBOT_NOW", utc)
    res = due_slot(cfg, tmp_state[0])
    assert (res[1] if res else None) == expected


def test_slot_done_is_not_repeated(monkeypatch, cfg, tmp_state):
    monkeypatch.setenv("SAUDEBOT_NOW", "2026-12-18T12:03:00+00:00")
    st = tmp_state[0]
    st.set_slot("2026-12-18", "09:00", status="published")
    assert due_slot(cfg, st) is None
    st.set_slot("2026-12-18", "09:00", status="error", attempts=1)
    assert due_slot(cfg, st) == ("2026-12-18", "09:00")   # reintento controlado
    st.set_slot("2026-12-18", "09:00", status="error", attempts=2)
    assert due_slot(cfg, st) is None                       # esgotou tentativas
    st.set_slot("2026-12-18", "09:00", status="publishing", attempts=1)
    assert due_slot(cfg, st) is None                       # nunca republica


def test_quota_guard_limits_and_pause(tmp_state):
    st = tmp_state[0]
    g = QuotaGuard(st, "gemini", per_day=2, per_run=5)
    g.consume()
    g.consume()
    with pytest.raises(QuotaExceeded):
        g.consume()
    g2 = QuotaGuard(st, "pexels", per_run=10)
    with pytest.raises(QuotaExceeded):
        g2.exhausted("429")
    with pytest.raises(QuotaExceeded):
        g2.check()  # pausado até o reset


def test_offline_script_passes_rules(cfg, topics, tmp_state):
    for t in topics.values():
        c = writer.write_offline(cfg, t)
        assert rule_check(cfg, t, c, tmp_state[1]) == [], t["id"]


@pytest.mark.parametrize("bad", [
    "Perca 10 kg em 30 dias com este truque garantido.",
    "Compre agora pelo link na bio com cupom.",
    "O ozempic resolve tudo.",
    "Este chá é a cura da obesidade.",
])
def test_rules_block_bad_claims(cfg, topics, tmp_state, bad):
    t = topics["perda_gradual_5_10"]
    c = writer.write_offline(cfg, t)
    c["script"] = bad + " " + c["script"]
    assert rule_check(cfg, t, c, tmp_state[1])


def test_invented_number_is_blocked(cfg, topics, tmp_state):
    t = topics["sono_7h"]
    c = writer.write_offline(cfg, t)
    c["script"] = c["script"].replace("7 horas", "9 horas")
    assert any("número 9" in i for i in rule_check(cfg, t, c, tmp_state[1]))


def test_caption_has_sources_and_disclaimer(cfg, topics):
    t = topics["sal_5g"]
    cap = writer.finalize_caption(cfg, t, writer.write_offline(cfg, t))
    assert "Fontes:" in cap and cfg["content"]["disclaimer"] in cap and "#saude" in cap
    assert len(cap) <= 2200


def test_ass_build(cfg):
    ass = video.build_ass(cfg, [("Olá mundo, isto é um teste.", 0.0, 2.0)], "Título", 3.0)
    assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass and "OLÁ MUNDO," in ass


def test_tiktok_chunk_rules():
    assert tiktok._source_info(3_000_000)[0]["total_chunk_count"] == 1
    info, chunk, count = tiktok._source_info(150 * 1024 * 1024)
    assert count == 15 and chunk == 10 * 1024 * 1024  # último bloco absorve o resto


def test_wer():
    assert audio.wer("a b c d", "a b c d") == 0
    assert audio.wer("a b c d", "a x c") == 0.5


def test_gemini_429_pauses_instead_of_retrying(monkeypatch, cfg, tmp_state):
    from saudebot import gemini

    class R:
        status_code, text = 429, "RESOURCE_EXHAUSTED"

    calls = []
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(gemini.requests, "post", lambda *a, **k: calls.append(1) or R())
    st = tmp_state[0]
    g = gemini.Gemini(cfg, QuotaGuard(st, "gemini", per_day=10, per_run=5))
    with pytest.raises(QuotaExceeded):
        g.generate_json("s", "p")
    assert len(calls) == 1 and st.paused_until("gemini") is not None


def _entry():
    return {"day": "2026-12-18", "slot": "09:00", "topic": "sono_7h", "title": "t", "video_sha": "x"}


def test_inbox_without_credentials_falls_back_to_artifact(monkeypatch, cfg, tmp_path, tmp_state):
    from saudebot import pipeline
    for k in ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_REFRESH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(pipeline, "OUT", tmp_path / "out")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"0")
    e = _entry()
    assert pipeline._deliver(cfg, tmp_state[0], e, video, "legenda", "inbox") == "delivered"
    assert e["mode"] == "artifact"


def test_pending_drafts_full_skips_without_error(monkeypatch, cfg, tmp_path, tmp_state):
    from saudebot import pipeline, tiktok as tk
    monkeypatch.setattr(tk, "has_credentials", lambda: True)

    def full(*a, **k):
        raise tk.PendingDraftsFull("cheio")
    monkeypatch.setattr(tk, "publish", full)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"0")
    assert pipeline._deliver(cfg, tmp_state[0], _entry(), video, "legenda", "inbox") == "skipped"
