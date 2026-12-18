"""Uso:
  python -m saudebot gate                      # há horário pendente agora? (usado pelo cron)
  python -m saudebot run [--slot HH:MM] [--offline] [--mode off|artifact|inbox|direct] [--topic ID]
  python -m saudebot status
"""
from __future__ import annotations

import argparse
import os
import sys

from .core import load_config, setup_logging


def main(argv=None) -> int:
    setup_logging()
    p = argparse.ArgumentParser(prog="saudebot")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gate")
    r = sub.add_parser("run")
    r.add_argument("--slot")
    r.add_argument("--offline", action="store_true", help="sem IA nem rede (teste)")
    r.add_argument("--mode", choices=["off", "artifact", "inbox", "direct"])
    r.add_argument("--topic")
    sub.add_parser("status")
    a = p.parse_args(argv)
    cfg = load_config()

    if a.cmd == "gate":
        from .core import State
        from .scheduler import due_slot
        due = due_slot(cfg, State())
        out = os.environ.get("GITHUB_OUTPUT")
        lines = [f"due={'true' if due else 'false'}", f"day={due[0] if due else ''}",
                 f"slot={due[1] if due else ''}"]
        if out:
            with open(out, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        print(" ".join(lines))
        return 0

    if a.cmd == "status":
        from .pipeline import status_report
        print(status_report())
        return 0

    from .pipeline import run
    from .scheduler import local_now
    now = local_now(cfg)
    day = os.environ.get("SAUDEBOT_DAY") or now.date().isoformat()
    slot = a.slot or f"manual-{now:%H%M}"
    status = run(cfg, day, slot, offline=a.offline, mode=a.mode, topic_id=a.topic)
    return 1 if status == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
