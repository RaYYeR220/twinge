"""Step A: do the pull request's own new tests distinguish the change?

Each test the PR adds or modifies is run on the PR head (three times, to
catch flakes) and on the probe tree (base source files + head test files).
A test that passes on head and fails on probe, with an assertion or
behaviour failure, distinguishes the change. A test that passes on both is
hollow for a fix or feature. Failures caused only by new names or new
arguments (ImportError, missing attribute, unexpected keyword) are labelled
``new_api``: the test exercises new surface but proves no behaviour.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .envs import PytestRun, collection_error_text, run_pytest, tree_pythonpath
from .tests_ast import TestDelta

HEAD_RUNS = 3


@dataclass
class StepATest:
    nodeid: str
    file: str
    delta_status: str
    head_runs: list[str] = field(default_factory=list)
    head: str = "not_run"  # passed | failed | flaky | skipped | not_run
    probe: str | None = None  # passed | failed | None
    probe_runs: list[str] = field(default_factory=list)
    probe_failure: str | None = None  # assertion | new_api | error
    probe_reason: str | None = None
    distinguishes: bool = False
    kind: str = "not_run"  # distinguishing | hollow | new_api | flaky | broken | skipped | not_run

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StepAResult:
    ran: bool
    tests: list[StepATest] = field(default_factory=list)
    head_run: PytestRun | None = None
    probe_run: PytestRun | None = None
    duration_s: float = 0.0
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ran": self.ran,
            "note": self.note,
            "duration_s": self.duration_s,
            "tests": [t.as_dict() for t in self.tests],
        }


def _aggregate_head(runs: list[PytestRun], nodeid: str) -> tuple[str, list[str]]:
    statuses = [r.status_for(nodeid) or "not_run" for r in runs]
    if all(s == "passed" for s in statuses):
        return "passed", statuses
    if any(s == "passed" for s in statuses):
        return "flaky", statuses
    if all(s in ("failed", "error") for s in statuses):
        return "failed", statuses
    if all(s == "skipped" for s in statuses):
        return "skipped", statuses
    return "not_run", statuses


def classify_probe_failure(reason: str | None, added_names: set[str]) -> str:
    """Classify why a test failed on the probe tree."""
    if not reason:
        return "error"
    low = reason
    if "ImportError" in low or "ModuleNotFoundError" in low:
        return "new_api"
    if "NameError" in low:
        return "new_api"
    if "AttributeError" in low and (any(n and n in low for n in added_names) or "has no attribute" in low):
        return "new_api"
    if "TypeError" in low and (
        any(n and n in low for n in added_names)
        or "required positional argument" in low
        or "unexpected keyword argument" in low
        or "positional arguments but" in low
        or "positional argument but" in low
    ):
        return "new_api"
    if "AssertionError" in low or "assert " in low:
        return "assertion"
    return "error"


def run_step_a(
    python: str,
    head_dir: str,
    probe_dir: str,
    deltas: list[TestDelta],
    added_names: set[str],
    timeout: int = 90,
    head_runs: int = HEAD_RUNS,
    log=None,
) -> StepAResult:
    if not deltas:
        return StepAResult(ran=False, note="the pull request adds or modifies no tests")
    targets = [d.nodeid for d in deltas]
    head_runs_list: list[PytestRun] = []
    for i in range(head_runs):
        head_runs_list.append(run_pytest(python, head_dir, targets=targets, timeout=timeout, env={"PYTHONPATH": tree_pythonpath(head_dir)}))
        if log:
            log(f"step A: head run {i + 1}/{head_runs}: {head_runs_list[-1].duration_s}s exit {head_runs_list[-1].exit_code}")
    probe = run_pytest(python, probe_dir, targets=targets, timeout=timeout, env={"PYTHONPATH": tree_pythonpath(probe_dir)})

    verdicts: list[StepATest] = []
    for d in deltas:
        tv = StepATest(nodeid=d.nodeid, file=d.file, delta_status=d.status)
        tv.head, tv.head_runs = _aggregate_head(head_runs_list, d.nodeid)
        if tv.head == "passed":
            status = probe.status_for(d.nodeid)
            reason: str | None = None
            if status is None:
                # not reported: collection error for this file?
                if any(d.file in ce for ce in probe.collection_errors):
                    tv.probe = "failed"
                    tv.probe_runs = ["failed"]
                    reason = collection_error_text(probe, d.file) or "collection error"
                else:
                    tv.probe = None
            elif status == "passed":
                tv.probe = "passed"
                tv.probe_runs = ["passed"]
            else:
                reason = probe.reasons.get(d.nodeid) or ""
                if status == "failed" or status == "error":
                    # confirm once: a flaky failure on probe is not evidence
                    confirm = run_pytest(python, probe_dir, targets=[d.nodeid], timeout=timeout, env={"PYTHONPATH": tree_pythonpath(probe_dir)})
                    cstatus = confirm.status_for(d.nodeid) or "not_run"
                    if cstatus == "passed":
                        tv.probe = "passed"
                        tv.probe_runs = ["failed", "passed"]
                    else:
                        tv.probe = "failed"
                        tv.probe_runs = ["failed", "failed"]
                        if not reason:
                            reason = confirm.reasons.get(d.nodeid) or ""
                else:
                    tv.probe = None
            if tv.probe == "failed":
                tv.probe_reason = (reason or "")[:300]
                tv.probe_failure = classify_probe_failure(reason, added_names)
                if tv.probe_failure in ("assertion", "error"):
                    tv.distinguishes = True
                    tv.kind = "distinguishing"
                else:
                    tv.kind = "new_api"
            elif tv.probe == "passed":
                tv.kind = "hollow"
            else:
                tv.kind = "not_run"
        elif tv.head == "flaky":
            tv.kind = "flaky"
        elif tv.head == "failed":
            tv.kind = "broken"
        elif tv.head == "skipped":
            tv.kind = "skipped"
        verdicts.append(tv)

    total = sum(r.duration_s for r in head_runs_list) + probe.duration_s
    return StepAResult(ran=True, tests=verdicts, head_run=head_runs_list[-1], probe_run=probe, duration_s=round(total, 2))
