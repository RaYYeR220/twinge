"""Field finding: how many tests added by recent merged PRs are hollow?

For each candidate pull request (merged, touches source and tests), run the
PR's new or modified test functions on the PR head and on the probe tree
(base source + head tests), and count them by outcome:

  distinguishing  fails on the old code with an assertion (pins the change)
  hollow          passes on the old code too (would be green with or without it)
  new_api         fails on the old code only with Import/Attribute/TypeError
  broken / flaky  does not pass reliably on the PR itself

Usage:
  python eval/field.py --candidates ../eval-cache/dataset-candidates.json --repos-dir ../eval-cache/repos --env-root ../eval-cache/envs --out results/field.json --sample 80
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from twinge.diffparse import parse_unified_diff  # noqa: E402
from twinge.engine import added_names  # noqa: E402
from twinge.envs import collection_error_text, create_env, python_in, run_pytest, tree_pythonpath  # noqa: E402
from twinge.repo import Repo, make_probe_tree  # noqa: E402
from twinge.step_a import classify_probe_failure  # noqa: E402
from twinge.tests_ast import new_or_modified_tests  # noqa: E402
from eval.dataset import _env_key  # noqa: E402


def analyse(repo_dir: Path, cand: dict, env_root: Path, timeout: int = 90) -> dict:
    repo = Repo(repo_dir)
    work = Path(tempfile.mkdtemp(prefix="twinge-field-"))
    out = {"repo": cand["repo"], "number": cand["number"], "title": cand["title"], "counts": {}, "deltas": 0, "error": ""}
    try:
        base, head = cand["base_sha"], cand["head_sha"]
        files = parse_unified_diff(repo.diff(base, head))
        head_tree = repo.worktree(head, work / "head")
        probe = work / "probe"
        shutil.copytree(head_tree, probe, ignore=shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules"))
        make_probe_tree(repo, probe, base, files)
        env_dir = _env_key(repo_dir, repo_dir.name, base, head, env_root)
        if not python_in(env_dir).exists():
            bt = repo.worktree(base, work / "base")
            try:
                res = create_env(bt, env_dir)
            finally:
                repo.remove_worktree(bt)
            if not res["ok"]:
                out["error"] = "env failed"
                return out
        run_env = work / "env"
        shutil.copytree(env_dir, run_env, symlinks=True)
        py = str(python_in(run_env))
        deltas = []
        for fd in files:
            if fd.is_test and fd.is_python and not fd.is_deleted:
                old = repo.show(base, fd.old_path) if not fd.is_new else None
                p = head_tree / fd.path
                new = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
                deltas.extend(new_or_modified_tests(old, new, fd.path))
        out["deltas"] = len(deltas)
        if not deltas:
            return out
        targets = [d.nodeid for d in deltas]
        hr = run_pytest(py, head_tree, targets=targets, timeout=timeout, env={"PYTHONPATH": tree_pythonpath(head_tree)})
        pr = run_pytest(py, probe, targets=targets, timeout=timeout, env={"PYTHONPATH": tree_pythonpath(probe)})
        names = added_names([f for f in files if f.is_source])
        counts = {"distinguishing": 0, "hollow": 0, "new_api": 0, "broken": 0, "flaky": 0, "skipped": 0, "not_run": 0}
        for d in deltas:
            hs = hr.status_for(d.nodeid)
            if hs == "passed":
                ps = pr.status_for(d.nodeid)
                reason = pr.reasons.get(d.nodeid) or ""
                if ps is None and any(d.file in ce for ce in pr.collection_errors):
                    ps = "failed"
                    reason = collection_error_text(pr, d.file)
                if ps == "passed":
                    counts["hollow"] += 1
                elif ps in ("failed", "error"):
                    kind = classify_probe_failure(reason, names)
                    counts["new_api" if kind == "new_api" else "distinguishing"] += 1
                else:
                    counts["not_run"] += 1
            elif hs == "failed" or hs == "error":
                counts["broken"] += 1
            elif hs == "skipped":
                counts["skipped"] += 1
            else:
                counts["flaky"] += 1
        out["counts"] = counts
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    finally:
        try:
            repo.remove_worktree(work / "head")
        except Exception:
            pass
        shutil.rmtree(work, ignore_errors=True)
    return out


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--candidates", required=True)
    p.add_argument("--repos-dir", required=True)
    p.add_argument("--env-root", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--sample", type=int, default=80)
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--timeout", type=int, default=90)
    args = p.parse_args()
    cands = json.loads(Path(args.candidates).read_text(encoding="utf-8"))
    rng = random.Random(args.seed)
    rng.shuffle(cands)
    picked = cands[: args.sample]
    results = []
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for i, c in enumerate(picked):
        r = analyse(Path(args.repos_dir) / c["repo"], c, Path(args.env_root), args.timeout)
        results.append(r)
        print(f"[{i + 1}/{len(picked)}] {c['repo']}#{c['number']} deltas={r['deltas']} {r['counts']} {r['error']}", flush=True)
        out_path.write_text(json.dumps(results, indent=1), encoding="utf-8")
    tot = {k: sum(r["counts"].get(k, 0) for r in results) for k in ("distinguishing", "hollow", "new_api", "broken", "flaky", "skipped", "not_run")}
    considered = tot["distinguishing"] + tot["hollow"]
    summary = {"prs": len(results), **tot, "total": considered, "hollow": tot["hollow"], "rate": round(tot["hollow"] / considered, 4) if considered else 0.0}
    out_path.with_name("field.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
