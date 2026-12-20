"""The Twinge engine: one call runs steps A, B, C and produces a report."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .diffparse import FileDiff, changed_lines, parse_unified_diff
from .envs import collection_error_text, create_env, python_in, run_pytest, tree_pythonpath
from .llm import Budget, LLMClient, ledger_summary, load_api_key
from .mutants import generate_mutants, judge_equivalence
from .repo import Repo, make_probe_tree
from .step_a import StepAResult, run_step_a
from .step_b import StepBResult, run_step_b
from .step_c import SuggestedTest, write_diff_directed_tests, write_missing_tests
from .tests_ast import TestDelta, new_or_modified_tests
from .verdict import Verdict, compute_verdict

REPORT_SCHEMA = "twinge.report/v1"


@dataclass
class Target:
    kind: str  # pr | local
    repo_path: str
    base_ref: str
    head_ref: str
    title: str = ""
    body: str = ""
    url: str = ""
    owner: str = ""
    repo: str = ""
    number: int | None = None
    author: str = ""
    base_sha: str = ""
    head_sha: str = ""


@dataclass
class EngineOptions:
    mutants: int = 12
    escalate: bool = True  # when every mutant is caught, ask for a harder round
    mutants_hard: int = 8
    max_suggested: int = 6
    concurrency: int = 8
    model: str = "auto"
    budget_usd: float | None = None
    ledger_path: str | None = None
    workdir: str | None = None
    env_cache: str | None = None
    write_tests: bool = True
    timeout_suite: int = 180
    timeout_test: int = 90
    step_c_budget_s: float = 300.0
    diff_tests: int = 3  # change-pinning tests when no PR test distinguishes the change
    reserve_diff_slots: bool = True  # keep room for change-pinning tests when the PR's tests are hollow
    timeout_mutant: int = 120
    workers: int = 4
    fast_suite_threshold_s: float = 60.0
    keep_workdir: bool = False
    llm: LLMClient | None = None
    api_key: str | None = None
    env_python: str | None = None  # reuse an existing interpreter instead of installing
    env_cache_readonly: bool = False  # cache dir may be read-only; build a private env on a miss
    extra_pip: list[str] = field(default_factory=list)
    session_id: str | None = None


EventFn = Callable[[dict], None]


def _emit(on_event: EventFn | None, event: dict) -> None:
    if on_event:
        try:
            on_event(event)
        except Exception:
            pass


def added_names(files: list[FileDiff]) -> set[str]:
    """Names a PR introduces (defs, classes, assignments, new parameters)."""
    names: set[str] = set()
    for fd in files:
        for h in fd.hunks:
            for line in h.lines:
                if line.tag != "+":
                    continue
                text = line.text
                m = re.match(r"\s*(?:async\s+)?def\s+(\w+)\s*\(([^)]*)\)", text)
                if m:
                    names.add(m.group(1))
                    for param in m.group(2).split(","):
                        p = param.strip().split("=")[0].split(":")[0].strip().lstrip("*")
                        if p and p not in ("self", "cls"):
                            names.add(p)
                    continue
                m = re.match(r"\s*class\s+(\w+)", text)
                if m:
                    names.add(m.group(1))
                    continue
                m = re.match(r"\s*(\w+)\s*(?::[^=]+)?=\s*[^=]", text)
                if m:
                    names.add(m.group(1))
    return names


def top_level_packages(files: list[FileDiff]) -> set[str]:
    pkgs: set[str] = set()
    for fd in files:
        if not fd.is_source:
            continue
        parts = Path(fd.path).with_suffix("").parts
        if parts and parts[0] in ("src", "lib"):
            parts = parts[1:]
        if parts and parts[0] != "__init__":
            pkgs.add(parts[0])
    return pkgs


def test_files_importing(head_tree: Path, packages: set[str]) -> list[str]:
    if not packages:
        return []
    pattern = re.compile(r"^\s*(?:from|import)\s+(?:" + "|".join(re.escape(p) for p in packages) + r")\b", re.M)
    out: list[str] = []
    for path in head_tree.rglob("*.py"):
        rel = path.relative_to(head_tree).as_posix()
        if any(part in (".git", ".venv", "venv", "node_modules", "__pycache__") for part in Path(rel).parts):
            continue
        name = path.name
        if not (name.startswith("test_") or name.endswith("_test.py") or "tests" in Path(rel).parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if pattern.search(text):
            out.append(rel)
    return sorted(out)


def find_anchor_test_file(head_tree: Path, source_files: list[FileDiff], changed_tests: list[str]) -> str | None:
    """Pick an existing test file to append suggested tests to."""
    if changed_tests:
        return changed_tests[0]
    candidates: list[Path] = []
    for path in head_tree.rglob("test_*.py"):
        rel = path.relative_to(head_tree).as_posix()
        if any(part in (".git", ".venv", "venv", "node_modules", "__pycache__") for part in Path(rel).parts):
            continue
        candidates.append(path)
    if not candidates:
        return None
    modules = {Path(fd.path).stem for fd in source_files}
    for c in candidates:
        stem = c.stem[len("test_") :]
        if stem in modules:
            return c.relative_to(head_tree).as_posix()
    return sorted(candidates)[0].relative_to(head_tree).as_posix()


MANIFEST_FILES = (
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt", "requirements-test.txt",
    "requirements_test.txt", "test-requirements.txt", "tox.ini", "pytest.ini", "uv.lock", "poetry.lock",
    "requirements/tests.txt", "requirements/test.txt", "requirements/dev.txt",
)


def env_cache_key(repo: Repo, base_sha: str, head_sha: str, target: Target) -> str:
    """Cache key for a virtualenv: repository identity + dependency manifests at base AND head.

    The cached environment is built from the BASE tree only (no pull request code or
    build hooks run during install), is keyed on the head manifests too so a PR that
    changes dependencies gets its own fresh environment, and is never executed in
    directly: each run works on a throwaway copy of it.
    """
    import hashlib

    h = hashlib.sha256()
    name = f"{target.owner}-{target.repo}" if target.repo else Path(target.repo_path).name
    h.update(name.encode())
    for ref in (base_sha, head_sha):
        for fname in MANIFEST_FILES:
            content = repo.show(ref, fname) or ""
            h.update(fname.encode() + b"\0" + content.encode("utf-8", "replace") + b"\0")
    return f"{name}-{h.hexdigest()[:12]}"


def classify_intent_heuristic(title: str) -> str:
    t = (title or "").lower()
    if re.search(r"\brefactor|cleanup|clean up|rename|move |typo|typing|simplif", t):
        return "refactor"
    if re.search(r"\bfix|bug|crash|error|regression|wrong|incorrect|handle|avoid|prevent|correct|issue", t):
        return "fix"
    if re.search(r"\bdocs?|documentation|readme|changelog", t):
        return "docs"
    return "feature"


async def classify_intent(llm: LLMClient, title: str, body: str, files: list[FileDiff], diff_text: str) -> tuple[str, str, dict]:
    from .prompts import INTENT_SYSTEM, INTENT_USER

    added = "\n".join(l.text for fd in files for h in fd.hunks for l in h.lines if l.tag == "+")[:3000]
    file_list = "\n".join(f"- {fd.path}" for fd in files)[:1500]
    user = INTENT_USER.format(title=title[:300], body=(body or "")[:2500], files=file_list, added=added)
    payload, result = await llm.complete_json(INTENT_SYSTEM, user, purpose="intent", max_tokens=1500)
    if result.ok and isinstance(payload, dict) and payload.get("intent") in ("fix", "feature", "refactor", "docs", "test", "other"):
        return str(payload["intent"]), str(payload.get("reason") or ""), result.record.as_dict()
    return classify_intent_heuristic(title), "heuristic (model unavailable)", result.record.as_dict()


def _report_skeleton(run_id: str, target: Target) -> dict[str, Any]:
    return {
        "schema": REPORT_SCHEMA,
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target": {
            "kind": target.kind,
            "url": target.url,
            "owner": target.owner,
            "repo": target.repo,
            "number": target.number,
            "title": target.title,
            "author": target.author,
        },
    }


def run(target: Target, options: EngineOptions | None = None, on_event: EventFn | None = None) -> dict[str, Any]:
    """Run the full pipeline synchronously and return the report dict."""
    options = options or EngineOptions()
    run_id = f"r-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    report = _report_skeleton(run_id, target)
    t_start = time.perf_counter()
    timing: dict[str, float] = {}

    def log(msg: str) -> None:
        _emit(on_event, {"type": "log", "message": msg})

    def stage(name: str, status: str, **data: Any) -> None:
        _emit(on_event, {"type": "stage", "stage": name, "status": status, **data})

    repo = Repo(target.repo_path)
    workdir = Path(options.workdir) if options.workdir else Path(tempfile.mkdtemp(prefix="twinge-run-"))
    workdir.mkdir(parents=True, exist_ok=True)
    head_tree: Path | None = None
    cleanup_needed = True
    try:
        # ---- git + diff -------------------------------------------------
        stage("fetch", "start")
        t0 = time.perf_counter()
        base_sha = target.base_sha or repo.merge_base(target.base_ref, target.head_ref)
        head_sha = target.head_sha or repo.resolve(target.head_ref)
        diff_text = repo.diff(base_sha, head_sha)
        diff_ctx = repo.diff_full(base_sha, head_sha, 3)
        files = parse_unified_diff(diff_text)
        source_files = [fd for fd in files if fd.is_source]
        test_files = [fd for fd in files if fd.is_test and fd.is_python and not fd.is_deleted]
        report["target"].update({"base_sha": base_sha, "head_sha": head_sha})
        report["diff"] = {
            "files": [
                {
                    "path": fd.path,
                    "is_test": fd.is_test,
                    "is_source": fd.is_source,
                    "is_new": fd.is_new,
                    "is_deleted": fd.is_deleted,
                    "added_lines": len(changed_lines(fd)),
                }
                for fd in files
            ]
        }
        head_tree = repo.worktree(head_sha, workdir / "head")
        probe_tree = workdir / "probe"
        shutil.copytree(head_tree, probe_tree, ignore=shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules"))
        make_probe_tree(repo, probe_tree, base_sha, files)
        timing["fetch"] = round(time.perf_counter() - t0, 2)
        stage("fetch", "done", seconds=timing["fetch"], files=len(files))
        if not files:
            report["verdict"] = Verdict(label="COULD_NOT_RUN", score=0.0, reasons=["the pull request changes no files"]).as_dict()
            report["timing"] = {"total_s": round(time.perf_counter() - t_start, 2), **timing}
            return report

        # ---- environment -------------------------------------------------
        stage("env", "start")
        t0 = time.perf_counter()
        env_error = ""
        if options.env_python:
            python = options.env_python
            env_ok = True
        else:
            cache_root = Path(options.env_cache) if options.env_cache else (Path.home() / ".twinge" / "envs")
            env_dir = cache_root / env_cache_key(repo, base_sha, head_sha, target)
            if python_in(env_dir).exists():
                env_ok = True
            else:
                if options.env_cache_readonly:
                    # The shared cache is read-only (a sandbox volume): build a private env for this run.
                    env_dir = workdir / "env-local"
                # Install from the BASE tree only: dependency build hooks never come from the PR.
                base_tree = repo.worktree(base_sha, workdir / "base")
                try:
                    res = create_env(base_tree, env_dir, extra_pip=options.extra_pip)
                finally:
                    repo.remove_worktree(base_tree)
                env_ok = bool(res["ok"])
                if not env_ok:
                    env_error = res.get("log", "")
            if env_ok:
                # Untrusted tests run against a throwaway COPY of the cached env, so
                # nothing they write into site-packages survives the run or reaches
                # the cached env reused by later runs.
                run_env = workdir / "env"
                shutil.copytree(env_dir, run_env, symlinks=True)
                python = str(python_in(run_env))
        timing["env"] = round(time.perf_counter() - t0, 2)
        stage("env", "done", seconds=timing["env"], ok=env_ok)

        # ---- LLM client ---------------------------------------------------
        llm = options.llm
        if llm is None:
            budget = Budget(cap_usd=options.budget_usd, ledger_path=options.ledger_path)
            llm = LLMClient(api_key=options.api_key or load_api_key(), model=options.model, budget=budget, concurrency=options.concurrency, session_id=options.session_id or run_id)

        # ---- test deltas + intent -----------------------------------------
        deltas: list[TestDelta] = []
        for fd in test_files:
            old_src = repo.show(base_sha, fd.old_path) if not fd.is_new else None
            new_path = head_tree / fd.path
            new_src = new_path.read_text(encoding="utf-8", errors="replace") if new_path.exists() else ""
            deltas.extend(new_or_modified_tests(old_src, new_src, fd.path))

        stage("intent", "start")
        intent, intent_reason, _ = asyncio.run(classify_intent(llm, target.title, target.body, files, diff_text))
        report["target"].update({"intent": intent, "intent_reason": intent_reason})
        stage("intent", "done", intent=intent)

        # ---- baseline full suite -------------------------------------------
        stage("baseline", "start")
        t0 = time.perf_counter()
        baseline = run_pytest(python, head_tree, targets=None, timeout=options.timeout_suite, env={"PYTHONPATH": tree_pythonpath(head_tree)})
        timing["baseline"] = round(time.perf_counter() - t0, 2)
        baseline_ok = baseline.exit_code == 0
        # A failing or uncollectable full suite is not an environment failure: some tests
        # may need optional services or submodules. Step A still runs the PR's own tests.
        report["baseline"] = {
            "exit_code": baseline.exit_code,
            "duration_s": baseline.duration_s,
            "passed": len([v for v in baseline.outcomes.values() if v == "passed"]),
            "failed": len([v for v in baseline.outcomes.values() if v in ("failed", "error")]),
            "collection_errors": baseline.collection_errors[:5],
            "error_tail": (baseline.output_tail[-400:] if (baseline.collection_errors and not baseline.outcomes) else ""),
        }
        stage("baseline", "done", seconds=timing["baseline"], ok=baseline_ok, tests=len(baseline.outcomes))

        # ---- step A ---------------------------------------------------------
        step_a = StepAResult(ran=False, note="skipped: environment failed")
        if env_ok:
            stage("step_a", "start")
            t0 = time.perf_counter()
            step_a = run_step_a(python, str(head_tree), str(probe_tree), deltas, added_names(source_files), timeout=options.timeout_test, log=log)
            timing["step_a"] = round(time.perf_counter() - t0, 2)
            stage("step_a", "done", seconds=timing["step_a"], **{"tests": len(step_a.tests), "distinguishing": len([t for t in step_a.tests if t.distinguishes])})
        report["step_a"] = step_a.as_dict()

        # ---- step B ---------------------------------------------------------
        step_b: StepBResult | None = None
        mutants = []
        if env_ok and source_files:
            stage("mutants", "start")
            t0 = time.perf_counter()
            mutants, mres = asyncio.run(generate_mutants(llm, diff_ctx, {fd.path for fd in source_files}, n=options.mutants))
            timing["mutants_llm"] = round(time.perf_counter() - t0, 2)
            stage("mutants", "done", seconds=timing["mutants_llm"], proposed=len(mutants), error=mres.error)
            if mutants:
                # Choose what to run: full suite when it is fast and green, otherwise
                # the PR's own tests plus test files importing the changed packages.
                targets: list[str] | None
                if baseline_ok and baseline.duration_s <= options.fast_suite_threshold_s:
                    targets = None
                else:
                    targets = [d.nodeid for d in deltas]
                    for tf in test_files_importing(head_tree, top_level_packages(source_files)):
                        if tf not in targets:
                            targets.append(tf)
                    # A file that cannot even be collected (missing optional dependency, submodule)
                    # would abort the whole pytest run; leave it out of the selected targets.
                    bad = list(baseline.collection_errors)
                    targets = [t for t in targets if not any(t == b or t.startswith(b + "::") or t.startswith(b) for b in bad)]
                    if not targets:
                        targets = None
                stage("step_b", "start")
                t0 = time.perf_counter()
                step_b = run_step_b(
                    python,
                    head_tree,
                    mutants,
                    targets=targets,
                    copies_dir=workdir / "copies",
                    workers=options.workers,
                    timeout=options.timeout_mutant,
                    suite_duration_s=baseline.duration_s,
                    log=log,
                )
                # Escalation: when every planted bug was caught, the easy mistakes are covered.
                # Ask for a second, harder round on the same lines (boundaries, edge cases, new branches).
                if options.escalate and step_b.valid and not step_b.survivors:
                    stage("mutants_hard", "start")
                    t1 = time.perf_counter()
                    hard, hres = asyncio.run(generate_mutants(llm, diff_ctx, {fd.path for fd in source_files}, n=options.mutants_hard, hard=True, id_offset=len(mutants)))
                    timing["mutants_hard_llm"] = round(time.perf_counter() - t1, 2)
                    stage("mutants_hard", "done", seconds=timing["mutants_hard_llm"], proposed=len(hard), error=hres.error)
                    if hard:
                        second = run_step_b(
                            python,
                            head_tree,
                            hard,
                            targets=targets,
                            copies_dir=workdir / "copies",
                            workers=options.workers,
                            timeout=options.timeout_mutant,
                            suite_duration_s=baseline.duration_s,
                            log=log,
                        )
                        step_b = StepBResult(
                            ran=True,
                            targets=step_b.targets,
                            suite_duration_s=step_b.suite_duration_s,
                            mutants=step_b.mutants + second.mutants,
                            duration_s=round(step_b.duration_s + second.duration_s, 2),
                            workers=step_b.workers,
                        )
                        mutants = step_b.mutants
                timing["step_b"] = round(time.perf_counter() - t0, 2)
                stage("step_b", "done", seconds=timing["step_b"], **{"valid": len(step_b.valid), "killed": len(step_b.killed), "survived": len(step_b.survivors)})
                if step_b.survivors:
                    stage("equivalence", "start")
                    asyncio.run(judge_equivalence(llm, mutants))
                    stage("equivalence", "done", flagged=len([m for m in step_b.valid if m.possibly_equivalent]))
                report["step_b"] = step_b.as_dict()
        if step_b is None:
            report["step_b"] = {"ran": False}

        # ---- step C -----------------------------------------------------------
        suggestions: list[SuggestedTest] = []
        if env_ok and step_b is not None and step_b.survivors and options.write_tests:
            anchor = find_anchor_test_file(head_tree, source_files, [fd.path for fd in test_files])
            if anchor:
                stage("step_c", "start")
                t0 = time.perf_counter()
                pins = any(t.distinguishes for t in step_a.tests)
                reserve = options.diff_tests if (options.reserve_diff_slots and not pins) else 0
                suggestions, stats = asyncio.run(
                    write_missing_tests(
                        llm,
                        python,
                        head_tree,
                        probe_tree,
                        workdir / "copies",
                        step_b.survivors,
                        [anchor],
                        max_tests=max(0, options.max_suggested - reserve),
                        timeout=options.timeout_test,
                        log=log,
                        added_names=added_names(source_files),
                        budget_s=options.step_c_budget_s,
                    )
                )
                timing["step_c"] = round(time.perf_counter() - t0, 2)
                stage("step_c", "done", seconds=timing["step_c"], **stats)
        # Change-pinning tests: when no test in the pull request distinguishes the change
        # (hollow or absent tests), write tests that pass on the PR and fail on the old code.
        diff_stats: dict = {}
        pr_tests_pin_change = any(t.distinguishes for t in step_a.tests)
        if env_ok and options.write_tests and options.diff_tests > 0 and not pr_tests_pin_change and len(suggestions) < options.max_suggested:
            anchor = find_anchor_test_file(head_tree, source_files, [fd.path for fd in test_files])
            if anchor:
                stage("step_c_diff", "start")
                t0 = time.perf_counter()
                src_paths = [fd.path for fd in source_files]
                source_diff = repo.git("diff", "--no-color", "-U3", base_sha, head_sha, "--", *src_paths)[:18000] if src_paths else ""
                diff_tests, diff_stats = asyncio.run(
                    write_diff_directed_tests(
                        llm,
                        python,
                        head_tree,
                        probe_tree,
                        workdir / "copies",
                        source_diff,
                        target.title,
                        target.body,
                        anchor,
                        max_tests=min(options.diff_tests, options.max_suggested - len(suggestions)),
                        timeout=options.timeout_test,
                        log=log,
                        added_names=added_names(source_files),
                        id_start=len(suggestions) + 1,
                        budget_s=min(240.0, options.step_c_budget_s),
                    )
                )
                timing["step_c_diff"] = round(time.perf_counter() - t0, 2)
                suggestions = suggestions + diff_tests
                stage("step_c_diff", "done", seconds=timing["step_c_diff"], **diff_stats)
        report["step_c"] = {
            "ran": bool(suggestions) or (step_b is not None and step_b.survivors and options.write_tests),
            "verified": len(suggestions),
            "mutant_tests": len([s for s in suggestions if s.basis == "kills-mutant"]),
            "diff_tests": len([s for s in suggestions if s.basis == "distinguishes-change"]),
            "diff_stats": diff_stats,
            "suggestions": [s.as_dict() for s in suggestions],
        }

        # ---- verdict ------------------------------------------------------------
        verdict = compute_verdict(intent, step_a, step_b, env_ok, env_error, suggested_tests=len(suggestions))
        report["verdict"] = verdict.as_dict()
        stage("verdict", "done", label=verdict.label, score=verdict.score)

        report["routing"] = {"session_id": llm.session_id, "summary": ledger_summary(llm.records), "calls": [r.as_dict() for r in llm.records]}
        timing["total"] = round(time.perf_counter() - t_start, 2)
        report["timing"] = timing
        report["budget"] = {"spent_usd": round(llm.budget.spent_usd, 6), "cap_usd": llm.budget.cap_usd}
        return report
    finally:
        if cleanup_needed and not options.keep_workdir:
            try:
                if head_tree is not None:
                    repo.remove_worktree(head_tree)
            except Exception:
                pass
            shutil.rmtree(workdir, ignore_errors=True)
        _emit(on_event, {"type": "done", "run_id": run_id})
