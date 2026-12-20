"""Merge evaluation shards into per-arm result files and summaries.

Usage:
  python eval/merge.py --results results
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from eval.run_eval import aggregate


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return []


def dedupe(items: list[dict]) -> list[dict]:
    seen: dict[tuple, dict] = {}
    for it in items:
        key = (it.get("repo"), it.get("pr"))
        if key not in seen:
            seen[key] = it
    return sorted(seen.values(), key=lambda x: (str(x.get("repo")), int(x.get("pr") or 0)))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--results", default="results")
    args = p.parse_args()
    res = Path(args.results)

    # Missing-test arm (Twinge with the PR's own test changes removed): head-to-head with naive.
    missing = dedupe(sum((load(res / f"missing-{s}.json") for s in ("a", "b", "c", "d", "e", "f", "g", "h")), []))
    if missing:
        (res / "twinge_missing.json").write_text(json.dumps(missing, indent=1), encoding="utf-8")
        summ = aggregate(missing, "twinge_missing")
        summ["arm"] = "twinge"
        (res / "twinge.summary.json").write_text(json.dumps(summ, indent=1), encoding="utf-8")
        print("twinge (missing tests):", {k: summ[k] for k in ("n", "errors", "caught_real_bug", "catch_rate", "kept_hollow", "kept_tests", "hollow_rate", "heldout_killed", "heldout_mutants", "heldout_kill_rate", "seconds_median", "cost_usd_per_pr")})

    naive = dedupe(load(res / "naive.json"))
    if naive:
        summ = aggregate(naive, "naive")
        (res / "naive.summary.json").write_text(json.dumps(summ, indent=1), encoding="utf-8")
        print("naive:", {k: summ[k] for k in ("n", "errors", "caught_real_bug", "catch_rate", "kept_hollow", "kept_tests", "hollow_rate", "heldout_killed", "heldout_mutants", "heldout_kill_rate", "seconds_median", "cost_usd_per_pr")})

    # With-tests arm (the product on real pull requests as opened): verdict distribution.
    wt = dedupe(sum((load(res / f"withtests-{s}.json") for s in ("a", "b", "c", "d", "e", "f")), []))
    # Runs whose model calls were refused by the provider's usage cap are not evidence about
    # Twinge; they are excluded and counted.
    capped = [x for x in wt if (x.get("routing") or {}).get("ok", 0) < (x.get("routing") or {}).get("calls", 0)]
    wt = [x for x in wt if x not in capped]
    if wt:
        (res / "twinge_with_tests.json").write_text(json.dumps(wt, indent=1), encoding="utf-8" if False else "utf-8")
        summ = aggregate(wt, "twinge")
        summ["arm"] = "twinge_with_tests"
        summ["excluded_capped"] = len(capped)
        (res / "twinge_with_tests.summary.json").write_text(json.dumps(summ, indent=1), encoding="utf-8")
        print("twinge (with PR tests):", {k: summ[k] for k in ("n", "verdicts", "caught_real_bug", "kept_tests", "kept_hollow", "heldout_killed", "heldout_mutants", "heldout_kill_rate", "seconds_median", "cost_usd_per_pr")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
