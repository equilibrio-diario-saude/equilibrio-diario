"""Configuração, registro de erros, estado persistente, histórico e guarda de cotas."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("SAUDEBOT_DATA", ROOT / "data"))
log = logging.getLogger("saudebot")


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )


def load_config(path: Path | None = None) -> dict:
    with open(path or ROOT / "config" / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_topics(path: Path | None = None) -> list[dict]:
    with open(path or ROOT / "config" / "topics.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)["topics"]


def now_utc() -> dt.datetime:
    fake = os.environ.get("SAUDEBOT_NOW")  # para testes
    if fake:
        return dt.datetime.fromisoformat(fake).astimezone(dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc)


def normalize_text(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9% ]+", " ", s).split())


def sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def secret(name: str) -> str | None:
    v = os.environ.get(name, "").strip()
    return v or None


# ---------------------------------------------------------------- erros
def record_error(stage: str, err: BaseException | str, **extra) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "errors.jsonl"
    entry = {"ts": now_utc().isoformat(timespec="seconds"), "stage": stage,
             "error": str(err)[:800], **extra}
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    lines = (lines + [json.dumps(entry, ensure_ascii=False)])[-300:]  # não acumula sem fim
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log.error("[%s] %s", stage, err)


# ---------------------------------------------------------------- estado
class State:
    """data/state.json: uso de cotas, pausas e status de cada horário."""

    def __init__(self, path: Path | None = None):
        self.path = path or DATA / "state.json"
        self.d = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.d.setdefault("usage", {})
        self.d.setdefault("pauses", {})
        self.d.setdefault("slots", {})

    def save(self) -> None:
        # mantém só 14 dias de slots e 3 meses de uso
        for key, keep in (("slots", 14), ("usage", 100)):
            for k in sorted(self.d[key])[:-keep]:
                del self.d[key][k]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.d, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                             encoding="utf-8")

    # uso
    def usage(self, period: str, counter: str) -> int:
        return self.d["usage"].get(period, {}).get(counter, 0)

    def add_usage(self, period: str, counter: str, n: int = 1) -> None:
        self.d["usage"].setdefault(period, {})[counter] = self.usage(period, counter) + n

    # pausas
    def paused_until(self, service: str) -> dt.datetime | None:
        p = self.d["pauses"].get(service)
        if not p:
            return None
        until = dt.datetime.fromisoformat(p["until"])
        if until <= now_utc():
            del self.d["pauses"][service]
            return None
        return until

    def pause(self, service: str, until: dt.datetime, reason: str) -> None:
        self.d["pauses"][service] = {"until": until.isoformat(timespec="seconds"), "reason": reason[:300]}
        log.warning("Serviço %s PAUSADO até %s: %s", service, until.isoformat(), reason)

    # slots
    def slot(self, day: str, slot: str) -> dict:
        return self.d["slots"].get(day, {}).get(slot, {})

    def set_slot(self, day: str, slot: str, **fields) -> None:
        cur = self.d["slots"].setdefault(day, {}).setdefault(slot, {})
        cur.update(fields)
        cur["updated"] = now_utc().isoformat(timespec="seconds")


class History:
    """data/history.jsonl: um registro por publicação/tentativa. Nunca guarda vídeos."""

    def __init__(self, path: Path | None = None):
        self.path = path or DATA / "history.jsonl"
        self.items = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.items.append(json.loads(line))

    def append(self, entry: dict) -> None:
        self.items.append(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def published(self) -> list[dict]:
        return [i for i in self.items if i.get("status") in ("published", "delivered")]

    def topic_last_used(self, topic_id: str) -> dt.datetime | None:
        ts = [i["ts"] for i in self.published() if i.get("topic") == topic_id]
        return dt.datetime.fromisoformat(max(ts)) if ts else None

    def has_script(self, script_hash: str) -> bool:
        return any(i.get("script_hash") == script_hash for i in self.items)

    def recent_titles(self, n: int = 60) -> list[str]:
        return [i.get("title", "") for i in self.published()[-n:]]

    def used_clips(self, n: int) -> set[str]:
        out: list[str] = []
        for i in self.items:
            out.extend(i.get("clips", []))
        return set(out[-n:])

    def posts_on(self, day: str) -> int:
        return sum(1 for i in self.published() if i.get("day") == day)


# ---------------------------------------------------------------- cotas
class QuotaExceeded(RuntimeError):
    pass


class QuotaGuard:
    """Limites próprios por dia/mês/execução. Ao receber 429 pausa o serviço até o reset."""

    def __init__(self, state: State, service: str, *, per_day: int | None = None,
                 per_month: int | None = None, per_run: int | None = None,
                 reset_tz: str = "America/Los_Angeles"):
        self.state, self.service = state, service
        self.per_day, self.per_month, self.per_run = per_day, per_month, per_run
        self.tz = ZoneInfo(reset_tz)
        self.run_count = 0

    def _day(self) -> str:
        return now_utc().astimezone(self.tz).date().isoformat()

    def _month(self) -> str:
        return self._day()[:7]

    def next_reset(self) -> dt.datetime:
        local = now_utc().astimezone(self.tz)
        tomorrow = (local + dt.timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
        return tomorrow.astimezone(dt.timezone.utc)

    def check(self) -> None:
        until = self.state.paused_until(self.service)
        if until:
            raise QuotaExceeded(f"{self.service} pausado até {until.isoformat()}")
        if self.per_run is not None and self.run_count >= self.per_run:
            raise QuotaExceeded(f"{self.service}: limite por execução ({self.per_run})")
        if self.per_day is not None and self.state.usage(self._day(), self.service) >= self.per_day:
            raise QuotaExceeded(f"{self.service}: limite diário próprio ({self.per_day})")
        if self.per_month is not None and self.state.usage(self._month(), self.service) >= self.per_month:
            raise QuotaExceeded(f"{self.service}: limite mensal próprio ({self.per_month})")

    def consume(self) -> None:
        self.check()
        self.run_count += 1
        self.state.add_usage(self._day(), self.service)
        if self.per_month is not None:
            self.state.add_usage(self._month(), self.service)

    def exhausted(self, reason: str) -> None:
        self.state.pause(self.service, self.next_reset(), reason)
        raise QuotaExceeded(f"{self.service}: cota gratuita esgotada ({reason[:120]})")


def with_retries(fn, *, attempts: int = 3, backoff: float = 4, retry_on=(Exception,), label: str = ""):
    for i in range(1, attempts + 1):
        try:
            return fn()
        except QuotaExceeded:
            raise
        except retry_on as e:  # noqa: PERF203
            if i == attempts:
                raise
            wait = backoff * (2 ** (i - 1))
            log.warning("%s falhou (tentativa %d/%d): %s — nova tentativa em %.0fs", label, i, attempts, e, wait)
            time.sleep(wait)


# ---------------------------------------------------------------- git
def git_checkpoint(message: str) -> None:
    """Salva data/ no repositório no meio da execução (só no GitHub Actions)."""
    if os.environ.get("SAUDEBOT_GIT_SYNC") != "1":
        return
    try:
        subprocess.run(["git", "add", "data"], cwd=ROOT, check=True)
        if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
            return
        subprocess.run(["git", "commit", "-q", "-m", message], cwd=ROOT, check=True)
        for _ in range(3):
            if subprocess.run(["git", "push", "-q"], cwd=ROOT).returncode == 0:
                return
            subprocess.run(["git", "pull", "-q", "--rebase", "-X", "theirs"], cwd=ROOT)
        log.warning("git push falhou no checkpoint '%s'", message)
    except Exception as e:  # o checkpoint nunca derruba a execução
        log.warning("checkpoint git falhou: %s", e)
