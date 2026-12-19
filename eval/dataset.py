"""Build the evaluation dataset from real merged pull requests.

Two phases:

  list      walk the git history of local clones and keep pull requests that
            touch at least one non-test Python file and one test file.
  qualify   run each pull request's own new tests on the PR head and on the
            probe tree (base source + head tests). A PR qualifies as a
            bug-fix benchmark item when at least one of its tests passes on
            head and fails on the old code with an assertion failure (not an
            ImportError / new-API error). That is decided by execution only.

Usage:
  python eval/dataset.py list --repos-dir ../eval-cache/repos --out ../eval-cache/dataset-candidates.json
  python eval/dataset.py qualify --candidates ../eval-cache/dataset-candidates.json --out ../eval-cache/dataset.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from twinge.diffparse import parse_unified_diff  # noqa: E402
from twinge.envs import create_env, python_in, run_pytest, tree_pythonpath  # noqa: E402
from twinge.repo import Repo, make_probe_tree  # noqa: E402
from twinge.step_a import classify_probe_failure  # noqa: E402
from twinge.tests_ast import new_or_modified_tests  # noqa: E402

MERGE_RE = re.compile(r"^Merge pull request #(\d+) from ")
SQUASH_RE = re.compile(r"\(#(\d+)\)\s*$")
MANIFESTS = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt", "requirements-test.txt", "tox.ini", "pytest.ini")


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        return ""
    return proc.stdout


def base_branch(repo: Path) -> str:
    out = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").strip()
    if out:
        return out
    for cand in ("origin/main", "origin/master"):
        if _git(repo, "rev-parse", "--verify", "--quiet", cand):
            return cand
    return "HEAD"


def list_candidates(repo_dir: Path, since: str, limit: int) -> list[dict]:
    base = base_branch(repo_dir)
    out = _git(repo_dir, "log", "--first-parent", f"--since={since}", "--format=%H%x1f%P%x1f%s", base)
    cands: list[dict] = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 3:
            continue
        sha, parents, subject = parts
        plist = parents.split()
        number = None
        head = base_sha = None
        m = MERGE_RE.match(subject)
        if m and len(plist) >= 2:
            number = int(m.group(1))
            base_sha, head = plist[0], plist[1]
            title = subject[m.end() :].split(" from ")[0]
        else:
            m = SQUASH_RE.search(subject)
            if m and plist:
                number = int(m.group(1))
                head, base_sha = sha, plist[0]
                title = subject[: m.start()].strip()
        if number is None or not head or not base_sha:
            continue
        names = _git(repo_dir, "diff", "--name-only", base_sha, head).splitlines()
        src = [n for n in names if n.endswith(".py") and not (Path(n).name.startswith("test_") or Path(n).name.endswith("_test.py") or "tests" in Path(n).parts)]
        tst = [n for n in names if n.endswith(".py") and (Path(n).name.startswith("test_") or Path(n).name.endswith("_test.py") or "tests" in Path(n).parts)]
        if not src or not tst:
            continue
        cands.append({"repo": repo_dir.name, "number": number, "title": title, "head_sha": head, "base_sha": base_sha, "source_files": src, "test_files": tst})
        if len(cands) >= limit:
            break
    return cands


def _env_key(repo_dir: Path, slug: str, base_sha: str, head_sha: str, env_root: Path) -> Path:
    h = hashlib.sha256()
    for ref in (base_sha, head_sha):
        for f in MANIFESTS:
            content = _git(repo_dir, "show", f"{ref}:{f}")
            h.update(f.encode() + b"\0" + content.encode() + b"\0")
    return env_root / f"{slug}-{h.hexdigest()[:12]}"


def qualify_one(repo_dir: Path, cand: dict, env_root: Path, timeout: int = 120, keep: bool = False) -> dict:
    repo = Repo(repo_dir)
    t0 = time.perf_counter()
    work = Path(tempfile.mkdtemp(prefix="twinge-ds-"))
    result = {**cand, "qualifying": False, "distinguishing": [], "n_deltas": 0, "reason": "", "error": ""}
    try:
        base_sha, head_sha = cand["base_sha"], cand["head_sha"]
        diff = repo.diff(base_sha, head_sha)
        files = parse_unified_diff(diff)
        head_tree = repo.worktree(head_sha, work / "head")
        probe_tree = work / "probe"
        shutil.copytree(head_tree, probe_tree, ignore=shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules"))
        make_probe_tree(repo, probe_tree, base_sha, files)
        env_dir = _env_key(repo_dir, repo_dir.name, base_sha, head_sha, env_root)
        if not python_in(env_dir).exists():
            base_tree = repo.worktree(base_sha, work / "base")
            try:
                res = create_env(base_tree, env_dir)
            finally:
                repo.remove_worktree(base_tree)
            if not res["ok"]:
                result["error"] = "env failed: " + res.get("log", "")[-300:]
                return result
        run_env = work / "env"
        shutil.copytree(env_dir, run_env, symlinks=True)
        python = str(python_in(run_env))
        deltas = []
        for fd in files:
            if fd.is_test and fd.is_python and not fd.is_deleted:
                old_src = repo.show(base_sha, fd.old_path) if not fd.is_new else None
                p = head_tree / fd.path
                new_src = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
                deltas.extend(new_or_modified_tests(old_src, new_src, fd.path))
        result["n_deltas"] = len(deltas)
        if not deltas:
            result["reason"] = "no added/modified test functions"
            return result
        targets = [d.nodeid for d in deltas]
        head_run = run_pytest(python, head_tree, targets=targets, timeout=timeout, env={"PYTHONPATH": tree_pythonpath(head_tree)})
        probe_run = run_pytest(python, probe_tree, targets=targets, timeout=timeout, env={"PYTHONPATH": tree_pythonpath(probe_tree)})
        from twinge.envs import collection_error_text
        from twinge.engine import added_names

        names = added_names([f for f in files if f.is_source])
        for d in deltas:
            hs = head_run.status_for(d.nodeid)
            if hs != "passed":
                continue
            ps = probe_run.status_for(d.nodeid)
            reason = probe_run.reasons.get(d.nodeid) or ""
            if ps is None and any(d.file in ce for ce in probe_run.collection_errors):
                ps = "failed"
                reason = collection_error_text(probe_run, d.file)
            if ps not in ("failed", "error"):
                continue
            kind = classify_probe_failure(reason, names)
            if kind in ("assertion", "error"):
                result["distinguishing"].append({"nodeid": d.nodeid, "failure": kind, "reason": reason[:200]})
        result["qualifying"] = bool(result["distinguishing"])
        if not result["qualifying"]:
            result["reason"] = "no test fails on the old code with an assertion"
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        if not keep:
            try:
                Repo(repo_dir).remove_worktree(work / "head")
            except Exception:
                pass
            shutil.rmtree(work, ignore_errors=True)
        result["seconds"] = round(time.perf_counter() - t0, 1)
    return result


def cmd_list(args: argparse.Namespace) -> int:
    repos_dir = Path(args.repos_dir)
    all_cands: list[dict] = []
    for d in sorted(p for p in repos_dir.iterdir() if (p / ".git").exists()):
        if args.repos and d.name not in args.repos:
            continue
        cands = list_candidates(d, args.since, args.limit)
        print(f"{d.name}: {len(cands)} candidates")
        all_cands.extend(cands)
    Path(args.out).write_text(json.dumps(all_cands, indent=1), encoding="utf-8")
    print(f"wrote {len(all_cands)} candidates to {args.out}")
    return 0


def cmd_qualify(args: argparse.Namespace) -> int:
    cands = json.loads(Path(args.candidates).read_text(encoding="utf-8"))
    repos_dir = Path(args.repos_dir)
    env_root = Path(args.env_root)
    out_path = Path(args.out)
    done: dict[str, dict] = {}
    if out_path.exists() and args.resume:
        for item in json.loads(out_path.read_text(encoding="utf-8")):
            done[f"{item['repo']}#{item['number']}"] = item
    results = list(done.values())
    for i, cand in enumerate(cands):
        key = f"{cand['repo']}#{cand['number']}"
        if key in done:
            continue
        if args.repos and cand["repo"] not in args.repos:
            continue
        res = qualify_one(repos_dir / cand["repo"], cand, env_root, timeout=args.timeout)
        results.append(res)
        flag = "QUALIFY" if res["qualifying"] else "skip"
        print(f"[{i + 1}/{len(cands)}] {key} {flag} deltas={res['n_deltas']} dist={len(res['distinguishing'])} {res.get('reason', '')} {res.get('error', '')} ({res.get('seconds')}s)", flush=True)
        out_path.write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(f"qualifying: {sum(1 for r in results if r['qualifying'])} / {len(results)}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("list")
    pl.add_argument("--repos-dir", required=True)
    pl.add_argument("--since", default="2025-01-01")
    pl.add_argument("--limit", type=int, default=40)
    pl.add_argument("--repos", nargs="*", default=None)
    pl.add_argument("--out", required=True)
    pl.set_defaults(func=cmd_list)
    pq = sub.add_parser("qualify")
    pq.add_argument("--candidates", required=True)
    pq.add_argument("--repos-dir", required=True)
    pq.add_argument("--env-root", required=True)
    pq.add_argument("--out", required=True)
    pq.add_argument("--timeout", type=int, default=120)
    pq.add_argument("--repos", nargs="*", default=None)
    pq.add_argument("--resume", action="store_true")
    pq.set_defaults(func=cmd_qualify)
    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
