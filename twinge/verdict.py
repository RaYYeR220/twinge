"""Turn execution results into a verdict. No model opinion enters the score."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .step_a import StepAResult
from .step_b import StepBResult

PROVEN_KILL_RATE = 0.8
PARTIAL_KILL_RATE = 0.5


@dataclass
class Verdict:
    label: str  # PROVEN | PARTIAL | UNPROVEN | COULD_NOT_RUN
    score: float
    raw_kill_rate: float = 0.0
    adjusted_kill_rate: float = 0.0
    distinguishing_tests: int = 0
    hollow_tests: int = 0
    new_api_tests: int = 0
    preserved_tests: int = 0
    broken_tests: int = 0
    flaky_tests: int = 0
    mutants_valid: int = 0
    mutants_killed: int = 0
    mutants_survived: int = 0
    suggested_tests: int = 0
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


def compute_verdict(
    intent: str,
    step_a: StepAResult,
    step_b: StepBResult | None,
    env_ok: bool,
    env_error: str = "",
    suggested_tests: int = 0,
) -> Verdict:
    if not env_ok:
        return Verdict(label="COULD_NOT_RUN", score=0.0, reasons=[f"could not build or run the test environment: {env_error[:300]}"], suggested_tests=suggested_tests)

    tests = step_a.tests
    dist = [t for t in tests if t.kind == "distinguishing"]
    hollow = [t for t in tests if t.kind == "hollow"]
    new_api = [t for t in tests if t.kind == "new_api"]
    broken = [t for t in tests if t.kind == "broken"]
    flaky = [t for t in tests if t.kind == "flaky"]
    skipped = [t for t in tests if t.kind == "skipped"]
    refactor = intent == "refactor"
    preserved = hollow if refactor else []

    v = Verdict(
        label="UNPROVEN",
        score=0.0,
        distinguishing_tests=len(dist),
        hollow_tests=0 if refactor else len(hollow),
        new_api_tests=len(new_api),
        preserved_tests=len(preserved),
        broken_tests=len(broken),
        flaky_tests=len(flaky),
        suggested_tests=suggested_tests,
    )
    reasons: list[str] = []

    if step_b is not None and step_b.ran:
        v.mutants_valid = len(step_b.valid)
        v.mutants_killed = len(step_b.killed)
        v.mutants_survived = len(step_b.survivors)
        v.raw_kill_rate = step_b.raw_kill_rate
        v.adjusted_kill_rate = step_b.adjusted_kill_rate
        v.score = v.raw_kill_rate

    not_run = [t for t in tests if t.kind == "not_run"]
    if tests and len(not_run) == len(tests) and not (step_b is not None and step_b.ran and step_b.valid):
        v.label = "COULD_NOT_RUN"
        v.reasons = ["the pull request's tests could not be run in this environment (collection error or missing dependency)"]
        return v
    if not tests:
        reasons.append("the pull request adds or modifies no tests")
    else:
        if dist:
            reasons.append(f"{len(dist)} of {len(tests)} new or modified tests fail on the old code (they pin the change)")
        if v.hollow_tests:
            reasons.append(f"{v.hollow_tests} of {len(tests)} tests pass on the old code too: hollow for a {intent}")
        if new_api:
            reasons.append(f"{len(new_api)} tests only exercise the new API (they fail on the old code with Import/Attribute/TypeError, not on behaviour)")
        if preserved:
            reasons.append(f"{len(preserved)} tests pass on both versions, as expected for a refactor")
        if broken:
            reasons.append(f"{len(broken)} tests fail on the pull request itself")
        if flaky:
            reasons.append(f"{len(flaky)} tests are flaky on the pull request (mixed results across 3 runs)")
        if skipped:
            reasons.append(f"{len(skipped)} tests were skipped")

    if step_b is not None and step_b.ran and v.mutants_valid:
        killed = v.mutants_killed
        valid = v.mutants_valid
        reasons.append(f"{killed} of {valid} planted bugs in the changed lines were caught by the tests ({v.raw_kill_rate:.0%})")
        if v.mutants_survived:
            eq = len([m for m in step_b.valid if m.possibly_equivalent])
            extra = f" ({eq} of them look semantically equivalent, excluded only from the adjusted rate)" if eq else ""
            reasons.append(f"{v.mutants_survived} planted bugs survived: the tests do not pin down that behaviour{extra}")
    elif step_b is not None and step_b.ran and not v.mutants_valid:
        v.notes.append("no valid mutants could be generated; the verdict rests on step A alone")

    all_unusable = bool(tests) and not dist and len(broken) + len(flaky) + len(skipped) == len(tests)
    if all_unusable and not (step_b is not None and step_b.ran and v.mutants_valid and not broken):
        v.label = "UNPROVEN"
        reasons.insert(0, "none of the pull request's tests pass reliably on the pull request itself")
        v.reasons = reasons
        return v

    if not v.mutants_valid:
        if dist and not refactor:
            v.label = "PARTIAL"
            reasons.append("without valid mutants the kill rate could not be measured")
        elif refactor and not broken and tests:
            v.label = "PARTIAL"
            reasons.append("refactor: behaviour-preservation could not be measured")
        else:
            v.label = "UNPROVEN"
    elif refactor:
        if v.raw_kill_rate >= PROVEN_KILL_RATE:
            v.label = "PROVEN"
        elif v.raw_kill_rate >= PARTIAL_KILL_RATE:
            v.label = "PARTIAL"
        else:
            v.label = "UNPROVEN"
    else:
        if dist and v.raw_kill_rate >= PROVEN_KILL_RATE:
            v.label = "PROVEN"
        elif dist or v.raw_kill_rate >= PARTIAL_KILL_RATE:
            v.label = "PARTIAL"
        else:
            v.label = "UNPROVEN"

    if v.label == "UNPROVEN" and v.hollow_tests:
        reasons.insert(0, f"every new test passes on the old code: the tests would be green with or without the change")
    v.reasons = reasons
    return v
