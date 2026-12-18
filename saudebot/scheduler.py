"""Decide se há um horário (slot) pendente agora. O cron roda de hora em hora; os horários vêm do config."""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from .core import State, now_utc

FINAL = {"published", "delivered", "validated", "skipped", "needs_review", "rejected"}


def local_now(cfg: dict) -> dt.datetime:
    return now_utc().astimezone(ZoneInfo(cfg["timezone"]))


def due_slot(cfg: dict, state: State) -> tuple[str, str] | None:
    """Retorna (dia, 'HH:MM') do slot a executar, ou None."""
    sch = cfg["schedule"]
    if not sch.get("enabled", True):
        return None
    now = local_now(cfg)
    day = now.date().isoformat()
    window = dt.timedelta(minutes=int(sch.get("window_minutes", 150)))
    for slot in sorted(sch["slots"]):
        hh, mm = map(int, slot.split(":"))
        start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if not (start <= now < start + window):
            continue
        st = state.slot(day, slot)
        if st.get("status") in FINAL or st.get("status") == "publishing":
            continue
        if st.get("status") == "paused_quota":
            continue  # cota esgotada: espera o próximo slot
        if int(st.get("attempts", 0)) >= int(sch.get("max_attempts", 2)):
            continue
        return day, slot
    return None
