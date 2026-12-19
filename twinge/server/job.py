"""One hosted run, executed inside a throwaway sandbox container.

Writes newline-delimited events to --events as they happen and the final
report to --out. The server only reads those two files.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--pr-url", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--events", required=True)
    p.add_argument("--budget", type=float, default=float(os.environ.get("TWINGE_RUN_BUDGET_USD", "0.20")))
    p.add_argument("--mutants", type=int, default=12)
    p.add_argument("--max-suggested", type=int, default=6)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--model", default="auto")
    args = p.parse_args()

    from twinge.engine import EngineOptions, run
    from twinge.github import prepare_pr

    events_path = Path(args.events)
    out_path = Path(args.out)

    def on_event(event: dict) -> None:
        with events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")

    try:
        target = prepare_pr(args.pr_url, cache_root=os.environ.get("TWINGE_REPO_CACHE") or None)
        options = EngineOptions(
            mutants=args.mutants,
            max_suggested=args.max_suggested,
            budget_usd=args.budget,
            model=args.model,
            workers=args.workers,
            env_cache=os.environ.get("TWINGE_ENV_CACHE") or None,
            env_cache_readonly=bool(os.environ.get("TWINGE_ENV_CACHE")),
            session_id=os.environ.get("TWINGE_SESSION_ID") or None,
        )
        report = run(target, options, on_event=on_event)
        out_path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        return 0
    except Exception as exc:  # noqa: BLE001
        err = {"error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-2000:]}
        out_path.write_text(json.dumps(err, indent=1), encoding="utf-8")
        on_event({"type": "error", "message": err["error"]})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
