"""Step B: run the test suite against each planted bug.

Mutants are spread over a pool of worker copies of the head tree; each
worker applies one mutant at a time, runs the selected tests, and restores
the file. A mutant is killed when at least one test fails (or the run
times out) with the mutant in place.
"""

from __future__ import annotations

import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .envs import run_pytest, tree_pythonpath
from .mutants import Mutant, apply_mutant_to_text

IGNORE = shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", ".mypy_cache", ".tox")


@dataclass
class StepBResult:
    ran: bool = False
    targets: list[str] = field(default_factory=list)
    suite_duration_s: float = 0.0
    mutants: list[Mutant] = field(default_factory=list)
    duration_s: float = 0.0
    workers: int = 1

    @property
    def valid(self) -> list[Mutant]:
        return [m for m in self.mutants if m.status == "applied"]

    @property
    def killed(self) -> list[Mutant]:
        return [m for m in self.valid if m.survived is False]

    @property
    def survivors(self) -> list[Mutant]:
        return [m for m in self.valid if m.survived is True]

    @property
    def raw_kill_rate(self) -> float:
        v = self.valid
        return round(len(self.killed) / len(v), 4) if v else 0.0

    @property
    def adjusted_kill_rate(self) -> float:
        v = [m for m in self.valid if not m.possibly_equivalent]
        return round(len([m for m in v if m.survived is False]) / len(v), 4) if v else 0.0

    def as_dict(self) -> dict:
        return {
            "ran": self.ran,
            "targets": self.targets,
            "suite_duration_s": self.suite_duration_s,
            "mutants_total": len(self.mutants),
            "mutants_valid": len(self.valid),
            "mutants_invalid": len(self.mutants) - len(self.valid),
            "killed": len(self.killed),
            "survived": len(self.survivors),
            "possibly_equivalent": len([m for m in self.valid if m.possibly_equivalent]),
            "raw_kill_rate": self.raw_kill_rate,
            "adjusted_kill_rate": self.adjusted_kill_rate,
            "duration_s": self.duration_s,
            "workers": self.workers,
            "mutants": [m.as_dict() for m in self.mutants],
        }


def _run_chunk(
    python: str,
    copy_dir: Path,
    originals: dict[str, str],
    mutants: list[Mutant],
    targets: list[str] | None,
    timeout: int,
    log,
    label: str,
) -> None:
    for m in mutants:
        rel = m.file
        text = originals.get(rel)
        if text is None:
            m.status = "invalid"
            m.outcome = "skipped"
            continue
        new_text, status = apply_mutant_to_text(text, m)
        m.status = status
        if new_text is None:
            m.outcome = "skipped"
            if log:
                log(f"step B[{label}]: {m.id} {status} ({m.file}:{m.line})")
            continue
        target_path = copy_dir / rel
        target_path.write_text(new_text, encoding="utf-8")
        try:
            t0 = time.perf_counter()
            run = run_pytest(python, copy_dir, targets=targets, timeout=timeout, env={"PYTHONPATH": tree_pythonpath(copy_dir)})
            if run.collection_errors and not run.outcomes and targets:
                # a target file could not be collected: retry without it rather than count a kill
                bad = list(run.collection_errors)
                kept = [t for t in targets if not any(t == b or t.startswith(b) for b in bad)]
                if kept and len(kept) < len(targets):
                    run = run_pytest(python, copy_dir, targets=kept, timeout=timeout, env={"PYTHONPATH": tree_pythonpath(copy_dir)})
            m.duration_s = round(time.perf_counter() - t0, 2)
        finally:
            target_path.write_text(text, encoding="utf-8")
        failed = sorted(nid for nid, st in run.outcomes.items() if st in ("failed", "error"))
        if failed or run.timed_out:
            m.survived = False
            m.outcome = "killed"
            m.killed_by = failed or ["<timeout>"]
        else:
            m.survived = True
            m.outcome = "survived"
        if log:
            log(f"step B[{label}]: {m.id} {m.outcome} in {m.duration_s}s ({m.file}:{m.line} {m.bug_class})")


def run_step_b(
    python: str,
    head_dir: str | Path,
    mutants: list[Mutant],
    targets: list[str] | None,
    copies_dir: str | Path,
    workers: int = 4,
    timeout: int = 120,
    suite_duration_s: float = 0.0,
    log=None,
) -> StepBResult:
    t0 = time.perf_counter()
    head_dir = Path(head_dir)
    copies_dir = Path(copies_dir)
    originals: dict[str, str] = {}
    for m in mutants:
        if m.file not in originals:
            p = head_dir / m.file
            originals[m.file] = p.read_text(encoding="utf-8") if p.exists() else None  # type: ignore[assignment]
    n_workers = max(1, min(workers, len(mutants)))
    copies: list[Path] = []
    for i in range(n_workers):
        dest = copies_dir / f"w{i}"
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(head_dir, dest, ignore=IGNORE)
        copies.append(dest)
    chunks: list[list[Mutant]] = [[] for _ in range(n_workers)]
    for i, m in enumerate(mutants):
        chunks[i % n_workers].append(m)
    threads: list[threading.Thread] = []
    for i, chunk in enumerate(chunks):
        th = threading.Thread(
            target=_run_chunk,
            args=(python, copies[i], originals, chunk, targets, timeout, log, f"w{i}"),
            daemon=True,
        )
        th.start()
        threads.append(th)
    for th in threads:
        th.join()
    result = StepBResult(
        ran=True,
        targets=list(targets) if targets else ["<full suite>"],
        suite_duration_s=suite_duration_s,
        mutants=mutants,
        duration_s=round(time.perf_counter() - t0, 2),
        workers=n_workers,
    )
    return result
