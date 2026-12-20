"""Step C: write the missing tests and verify them by running them.

For each surviving mutant the model writes a pytest test. A test is kept
only when it passes on the pull request's code three times in a row and
fails with the mutant applied. Failed attempts are sent back to the model
for repair (at most two rounds). Kept tests become committable GitHub
suggestion blocks appended to the nearest existing test file.
"""

from __future__ import annotations

import ast
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .envs import PytestRun, collection_error_text, run_pytest, tree_pythonpath
from .llm import LLMClient
from .mutants import Mutant, apply_mutant_to_text
from .prompts import REPAIR_DIFF_SYSTEM, REPAIR_DIFF_USER, REPAIR_SYSTEM, REPAIR_USER, WRITE_DIFF_SYSTEM, WRITE_DIFF_USER, WRITE_TEST_SYSTEM, WRITE_TEST_USER

IGNORE = shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", ".mypy_cache", ".tox")


@dataclass
class SuggestedTest:
    id: str
    file: str
    insert_after_line: int
    code: str
    test_name: str
    target_mutant: str
    basis: str = "kills-mutant"  # kills-mutant | distinguishes-change
    passes_head_runs: int = 0
    fails_target_mutant: bool = False
    fails_on_probe: bool | None = None
    repair_rounds: int = 0
    verified: bool = False
    suggestion_block: str = ""
    note: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def function_context(file_text: str, line: int, max_lines: int = 90) -> tuple[str, int]:
    """Return (source, start_line) of the enclosing function for a 1-based line."""
    try:
        tree = ast.parse(file_text)
    except SyntaxError:
        return "", 1
    best: ast.AST | None = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line <= (node.end_lineno or node.lineno):
            if best is None or node.lineno > best.lineno:  # innermost wins
                best = node
    lines = file_text.splitlines()
    if best is None:
        start = max(1, line - 15)
        end = min(len(lines), line + 15)
    else:
        start = best.lineno
        end = min(best.end_lineno or best.lineno, start + max_lines - 1)
    return "\n".join(lines[start - 1 : end]), start


def format_suggestion_block(last_line: str, code: str) -> str:
    """A GitHub suggestion block that cannot be broken out of by backticks in the content."""
    body = code.rstrip("\n")
    content = last_line.rstrip("\n") + "\n" + body
    longest = max((len(run) for run in re.findall(r"`+", content)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}suggestion\n{content}\n{fence}"


def _clean_code(code: str) -> str:
    code = code.strip("\n")
    if code.startswith("```"):
        code = code.strip("`")
        if code.startswith("python"):
            code = code[len("python") :]
        code = code.strip("\n")
    return code + "\n"


def _verify(
    python: str,
    head_copy: Path,
    mutant_copy: Path,
    probe_copy: Path | None,
    rel_file: str,
    test_name: str,
    timeout: int,
    head_runs: int = 3,
    added_names: set[str] | None = None,
) -> tuple[bool, bool, bool | None, str, str]:
    """Run the candidate test. Returns (head_ok, mutant_killed, fails_on_probe, head_status, output)."""
    nodeid = f"{rel_file}::{test_name}"
    last_out = ""
    head_ok = True
    for _ in range(head_runs):
        run = run_pytest(python, head_copy, targets=[nodeid], timeout=timeout, env={"PYTHONPATH": tree_pythonpath(head_copy)})
        status = run.status_for(nodeid)
        last_out = run.output_tail
        if status != "passed":
            head_ok = False
            break
    if not head_ok:
        return False, False, None, "failed", last_out
    mrun = run_pytest(python, mutant_copy, targets=[nodeid], timeout=timeout, env={"PYTHONPATH": tree_pythonpath(mutant_copy)})
    mstatus = mrun.status_for(nodeid)
    killed = mstatus in ("failed", "error") or mrun.exit_code != 0 or mrun.timed_out
    if not killed:
        last_out = mrun.output_tail
    fails_probe: bool | None = None
    if probe_copy is not None:
        prun = run_pytest(python, probe_copy, targets=[nodeid], timeout=timeout, env={"PYTHONPATH": tree_pythonpath(probe_copy)})
        pstatus = prun.status_for(nodeid)
        reason = prun.reasons.get(nodeid) or ""
        if pstatus is None and prun.collection_errors:
            reason = collection_error_text(prun, rel_file) or "collection error"
        if pstatus in ("failed", "error") or (pstatus is None and prun.exit_code != 0):
            # Failing on the old code only because a new name is missing is not evidence
            # that the test pins behaviour; classify like step A does.
            from .step_a import classify_probe_failure

            fails_probe = classify_probe_failure(reason, added_names or set()) != "new_api"
        else:
            fails_probe = False
    return True, killed, fails_probe, ("passed" if killed else "passed"), last_out


async def write_missing_tests(
    llm: LLMClient,
    python: str,
    head_dir: str | Path,
    probe_dir: str | Path | None,
    copies_dir: str | Path,
    survivors: list[Mutant],
    test_files: list[str],
    max_tests: int = 6,
    timeout: int = 90,
    max_repairs: int = 2,
    log=None,
    added_names: set[str] | None = None,
    budget_s: float = 300.0,
) -> tuple[list[SuggestedTest], dict]:
    """Write, verify and collect missing tests for surviving mutants."""
    t0 = time.perf_counter()
    head_dir = Path(head_dir)
    copies_dir = Path(copies_dir)
    stats = {"attempted": 0, "verified": 0, "llm_calls": 0}
    suggestions: list[SuggestedTest] = []

    candidates = [m for m in survivors if not m.possibly_equivalent][:max_tests]
    if not candidates:
        return suggestions, stats

    # Worker copies
    stepc_dir = copies_dir / "stepc"
    if stepc_dir.exists():
        shutil.rmtree(stepc_dir, ignore_errors=True)
    shutil.copytree(head_dir, stepc_dir, ignore=IGNORE)
    probe_copy: Path | None = None
    if probe_dir is not None:
        probe_copy = copies_dir / "stepc_probe"
        if probe_copy.exists():
            shutil.rmtree(probe_copy, ignore_errors=True)
        shutil.copytree(Path(probe_dir), probe_copy, ignore=IGNORE)

    # The existing test file we will append to: the first changed test file, or the first test file.
    anchor_file = test_files[0] if test_files else None
    if anchor_file is None:
        return suggestions, stats
    anchor_path = head_dir / anchor_file
    anchor_text = anchor_path.read_text(encoding="utf-8") if anchor_path.exists() else ""
    anchor_last_line = anchor_text.splitlines()[-1] if anchor_text.strip() else ""
    anchor_dir = str(Path(anchor_file).parent).replace("\\", "/")
    if anchor_dir == ".":
        anchor_dir = ""
    existing_excerpt = anchor_text[-3500:]

    for idx, m in enumerate(candidates):
        if time.perf_counter() - t0 > budget_s:
            if log:
                log(f"step C: time budget of {budget_s:.0f}s reached, {stats['verified']} verified so far")
            break
        stats["attempted"] += 1
        sid = f"s{idx + 1}"
        src_path = head_dir / m.file
        file_text = src_path.read_text(encoding="utf-8")
        fn_src, fn_start = function_context(file_text, m.line)
        user = WRITE_TEST_USER.format(
            file=m.file,
            function_src=fn_src[:9000],
            line=m.line,
            original=m.original,
            replacement=m.replacement,
            rationale=m.rationale or m.bug_class,
            existing_tests=existing_excerpt[:3500],
        )
        payload, res = await llm.complete_json(WRITE_TEST_SYSTEM, user, purpose="write_test", max_tokens=16000)
        stats["llm_calls"] += 1
        if not res.ok or not isinstance(payload, dict) or not payload.get("code"):
            if log:
                log(f"step C: {sid} no test from model ({res.error})")
            continue
        test_name = str(payload.get("test_name") or "").strip()
        code = _clean_code(str(payload["code"]))
        if not test_name or f"def {test_name}" not in code:
            try:
                tree = ast.parse(code)
                fns = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")]
                test_name = fns[0] if fns else ""
            except SyntaxError:
                test_name = ""
        if not test_name:
            continue

        rel_file = f"{anchor_dir}/test_twinge_suggested_{sid}.py" if anchor_dir else f"test_twinge_suggested_{sid}.py"
        mutant_copy = copies_dir / f"stepc_mut_{sid}"
        if mutant_copy.exists():
            shutil.rmtree(mutant_copy, ignore_errors=True)
        shutil.copytree(head_dir, mutant_copy, ignore=IGNORE)
        mutated_text, mstatus = apply_mutant_to_text(file_text, m)
        if mutated_text is None:
            continue
        (mutant_copy / m.file).write_text(mutated_text, encoding="utf-8")

        repair_rounds = 0
        verified = False
        fails_probe: bool | None = None
        head_ok = killed = False
        for attempt in range(max_repairs + 1):
            cand_text = ("\n" + code) if attempt == 0 else code
            for d in (stepc_dir, mutant_copy):
                target = d / rel_file
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(cand_text, encoding="utf-8")
            if probe_copy is not None:
                target = probe_copy / rel_file
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(cand_text, encoding="utf-8")
            head_ok, killed, fails_probe, _hs, out = _verify(python, stepc_dir, mutant_copy, probe_copy, rel_file, test_name, timeout, added_names=added_names)
            if head_ok and killed:
                verified = True
                break
            if attempt >= max_repairs:
                break
            repair_rounds += 1
            ruser = REPAIR_USER.format(
                line=m.line,
                original=m.original,
                replacement=m.replacement,
                code=code,
                head_status="passed" if head_ok else "failed",
                mutant_status="failed (good)" if killed else "passed (bad: the mutant was not caught)",
                output=out[-2000:],
            )
            rpayload, rres = await llm.complete_json(REPAIR_SYSTEM, ruser, purpose="repair_test", max_tokens=16000)
            stats["llm_calls"] += 1
            if not rres.ok or not isinstance(rpayload, dict) or not rpayload.get("code"):
                break
            new_code = _clean_code(str(rpayload["code"]))
            new_name = str(rpayload.get("test_name") or test_name).strip() or test_name
            if f"def {new_name}" not in new_code:
                new_name = test_name
            test_name = new_name
            code = new_code

        shutil.rmtree(mutant_copy, ignore_errors=True)
        if verified:
            stats["verified"] += 1
            suggestions.append(
                SuggestedTest(
                    id=sid,
                    file=anchor_file,
                    insert_after_line=len(anchor_text.splitlines()),
                    code=code,
                    test_name=test_name,
                    target_mutant=m.id,
                    passes_head_runs=3,
                    fails_target_mutant=True,
                    fails_on_probe=fails_probe,
                    repair_rounds=repair_rounds,
                    verified=True,
                    suggestion_block=format_suggestion_block(anchor_last_line, code),
                )
            )
            if log:
                log(f"step C: {sid} verified {test_name} kills {m.id} (repairs={repair_rounds}, fails_on_probe={fails_probe})")
        elif log:
            log(f"step C: {sid} not verified (head_ok={head_ok}, killed={killed})")

    if log:
        log(f"step C: {stats['verified']}/{stats['attempted']} verified in {time.perf_counter() - t0:.1f}s")
    return suggestions, stats


def _name_of(code: str, fallback: str) -> str:
    try:
        tree = ast.parse(code)
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"):
                return n.name
    except SyntaxError:
        pass
    return fallback


async def write_diff_directed_tests(
    llm: LLMClient,
    python: str,
    head_dir: str | Path,
    probe_dir: str | Path | None,
    copies_dir: str | Path,
    source_diff: str,
    title: str,
    body: str,
    anchor_file: str,
    max_tests: int = 3,
    timeout: int = 90,
    max_repairs: int = 2,
    log=None,
    added_names: set[str] | None = None,
    id_start: int = 1,
    budget_s: float = 240.0,
) -> tuple[list[SuggestedTest], dict]:
    """Tests that pin the change itself: pass on the PR head and fail on the old code.

    Used when no test in the pull request distinguishes the change (hollow or absent
    tests). Every kept test is verified by execution on the probe tree.
    """
    from .step_a import classify_probe_failure

    t0 = time.perf_counter()
    head_dir = Path(head_dir)
    copies_dir = Path(copies_dir)
    stats = {"attempted": 0, "verified": 0, "llm_calls": 0}
    out: list[SuggestedTest] = []
    if probe_dir is None or max_tests <= 0:
        return out, stats
    probe_copy = copies_dir / "stepc_probe_diff"
    if probe_copy.exists():
        shutil.rmtree(probe_copy, ignore_errors=True)
    shutil.copytree(Path(probe_dir), probe_copy, ignore=IGNORE)
    anchor_path = head_dir / anchor_file
    anchor_text = anchor_path.read_text(encoding="utf-8") if anchor_path.exists() else ""
    anchor_last_line = anchor_text.splitlines()[-1] if anchor_text.strip() else ""
    anchor_dir = str(Path(anchor_file).parent).replace("\\", "/")
    if anchor_dir == ".":
        anchor_dir = ""
    existing_excerpt = anchor_text[-3000:]

    user = WRITE_DIFF_USER.format(n=max_tests, title=title[:200], body=(body or "(none)")[:1500], diff=source_diff[:18000], existing_tests=existing_excerpt)
    payload, res = await llm.complete_json(WRITE_DIFF_SYSTEM, user, purpose="write_diff_test", max_tokens=16000)
    stats["llm_calls"] += 1
    tests = []
    if res.ok and isinstance(payload, dict) and isinstance(payload.get("tests"), list):
        tests = [t for t in payload["tests"] if isinstance(t, dict) and t.get("code")][:max_tests]
    for i, t in enumerate(tests):
        if time.perf_counter() - t0 > budget_s:
            break
        stats["attempted"] += 1
        sid = f"s{id_start + len(out)}"
        code = _clean_code(str(t["code"]))
        test_name = str(t.get("test_name") or "").strip() or _name_of(code, f"test_twinge_{sid}")
        if f"def {test_name}" not in code:
            test_name = _name_of(code, test_name)
        rel_file = f"{anchor_dir}/test_twinge_suggested_{sid}.py" if anchor_dir else f"test_twinge_suggested_{sid}.py"
        repairs = 0
        verified = False
        for attempt in range(max_repairs + 1):
            for d in (head_dir, probe_copy):
                target = d / rel_file
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(code, encoding="utf-8")
            nodeid = f"{rel_file}::{test_name}"
            head_ok = True
            for _ in range(3):
                hr = run_pytest(python, head_dir, targets=[nodeid], timeout=timeout, env={"PYTHONPATH": tree_pythonpath(head_dir)})
                if hr.status_for(nodeid) != "passed":
                    head_ok = False
                    out_tail = hr.output_tail
                    break
            if not head_ok:
                head_status, probe_status = "failed", "not run"
            else:
                pr = run_pytest(python, probe_copy, targets=[nodeid], timeout=timeout, env={"PYTHONPATH": tree_pythonpath(probe_copy)})
                pstatus = pr.status_for(nodeid)
                reason = pr.reasons.get(nodeid) or ""
                if pstatus is None and pr.collection_errors:
                    reason = collection_error_text(pr, rel_file) or "collection error"
                fails_probe = False
                if pstatus in ("failed", "error") or (pstatus is None and pr.exit_code != 0):
                    fails_probe = classify_probe_failure(reason, added_names or set()) != "new_api"
                head_status = "passed"
                probe_status = ("failed (good)" if fails_probe else "passed (bad: the test passes on the old code too)") if pstatus is not None or pr.exit_code != 0 else "error"
                out_tail = pr.output_tail
                if fails_probe:
                    verified = True
                    break
            if attempt >= max_repairs:
                break
            repairs += 1
            rpayload, rres = await llm.complete_json(REPAIR_DIFF_SYSTEM, REPAIR_DIFF_USER.format(code=code, head_status=head_status, probe_status=probe_status, output=out_tail[-2000:]), purpose="repair_diff_test", max_tokens=16000)
            stats["llm_calls"] += 1
            if not rres.ok or not isinstance(rpayload, dict) or not rpayload.get("code"):
                break
            code = _clean_code(str(rpayload["code"]))
            new_name = str(rpayload.get("test_name") or test_name).strip() or test_name
            if f"def {new_name}" not in code:
                new_name = _name_of(code, test_name)
            test_name = new_name
        if verified:
            stats["verified"] += 1
            out.append(
                SuggestedTest(
                    id=sid,
                    file=anchor_file,
                    insert_after_line=len(anchor_text.splitlines()),
                    code=code,
                    test_name=test_name,
                    target_mutant="",
                    basis="distinguishes-change",
                    passes_head_runs=3,
                    fails_target_mutant=False,
                    fails_on_probe=True,
                    repair_rounds=repairs,
                    verified=True,
                    suggestion_block=format_suggestion_block(anchor_last_line, code),
                )
            )
            if log:
                log(f"step C: {sid} verified {test_name} pins the change (passes on PR, fails on old code; repairs={repairs})")
        elif log:
            log(f"step C: {sid} not verified (diff-directed)")
    if log:
        log(f"step C: {stats['verified']}/{stats['attempted']} diff-directed tests verified in {time.perf_counter() - t0:.1f}s")
    return out, stats
