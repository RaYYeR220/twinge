from twinge.mutants import Mutant, apply_mutant_to_text, parse_mutants
from twinge.step_a import StepAResult, StepATest, classify_probe_failure
from twinge.step_b import StepBResult
from twinge.verdict import compute_verdict

SRC = "def f(x):\n    if x > 0:\n        return x * 2\n    return 0\n"


def _m(line, original, replacement):
    return Mutant(id="m1", file="a.py", line=line, original=original, replacement=replacement)


def test_apply_mutant_uses_file_indentation_and_returns_applied():
    new_text, status = apply_mutant_to_text(SRC, _m(3, "return x * 2", "return x + 2"))
    assert status == "applied"
    assert "        return x + 2" in new_text


def test_apply_mutant_statuses():
    assert apply_mutant_to_text(SRC, _m(3, "not there", "x"))[1] == "invalid"
    assert apply_mutant_to_text(SRC, _m(3, "return x * 2", "return x * 2"))[1] == "noop"
    assert apply_mutant_to_text(SRC, _m(3, "return x * 2", "return x +"))[1] == "parse_error"
    # whitespace-only change is a noop (same AST)
    assert apply_mutant_to_text(SRC, _m(3, "return x * 2", "return  x  *  2"))[1] == "noop"


def test_apply_mutant_finds_line_near_reported_number():
    new_text, status = apply_mutant_to_text(SRC, _m(2, "return x * 2", "return x - 2"))
    assert status == "applied" and "return x - 2" in new_text


def test_parse_mutants_filters_unknown_files_and_caps():
    payload = {"mutants": [
        {"file": "a.py", "line": 1, "original": "x", "replacement": "y"},
        {"file": "other.py", "line": 1, "original": "x", "replacement": "y"},
        {"file": "a.py", "line": 2, "original": "p", "replacement": "q"},
        {"file": "a.py", "line": 3, "original": "r", "replacement": "s"},
    ]}
    out = parse_mutants(payload, {"a.py"}, limit=2)
    assert [m.id for m in out] == ["m1", "m2"]
    assert all(m.file == "a.py" for m in out)


def test_classify_probe_failure():
    assert classify_probe_failure("ImportError: cannot import name 'clamp' from 'calc'", set()) == "new_api"
    assert classify_probe_failure("TypeError: f() got an unexpected keyword argument 'strict'", {"strict"}) == "new_api"
    assert classify_probe_failure("AssertionError: assert 1 == 0", set()) == "assertion"
    assert classify_probe_failure("ValueError: boom", set()) == "error"
    assert classify_probe_failure(None, set()) == "error"


def _tv(kind, distinguishes=False):
    return StepATest(nodeid=f"t::{kind}", file="t.py", delta_status="added", kind=kind, distinguishes=distinguishes)


def _sb(killed, survived, eq=0):
    ms = [Mutant("m1", "a.py", 1, "a", "b", status="applied", survived=False, outcome="killed")] * killed + [
        Mutant(f"s{i}", "a.py", 1, "a", "b", status="applied", survived=True, outcome="survived", possibly_equivalent=(i < eq)) for i in range(survived)
    ]
    return StepBResult(ran=True, mutants=ms)


def test_verdict_proven_needs_distinguishing_and_high_kill_rate():
    a = StepAResult(ran=True, tests=[_tv("distinguishing", True)])
    assert compute_verdict("fix", a, _sb(9, 1), True).label == "PROVEN"
    assert compute_verdict("fix", a, _sb(5, 5), True).label == "PARTIAL"
    assert compute_verdict("fix", StepAResult(ran=True, tests=[_tv("hollow")]), _sb(1, 9), True).label == "UNPROVEN"


def test_verdict_refactor_allows_tests_passing_on_base():
    a = StepAResult(ran=True, tests=[_tv("hollow")])
    v = compute_verdict("refactor", a, _sb(9, 1), True)
    assert v.label == "PROVEN"
    assert v.preserved_tests == 1 and v.hollow_tests == 0


def test_verdict_equivalent_mutants_stay_in_raw_rate():
    a = StepAResult(ran=True, tests=[_tv("distinguishing", True)])
    sb = _sb(7, 3, eq=3)
    v = compute_verdict("fix", a, sb, True)
    assert v.raw_kill_rate == 0.7 and v.adjusted_kill_rate == 1.0
    # raw rate governs the verdict: 70% is not PROVEN
    assert v.label == "PARTIAL"


def test_verdict_could_not_run_when_env_fails():
    v = compute_verdict("fix", StepAResult(ran=False), None, False, "uv install failed")
    assert v.label == "COULD_NOT_RUN"
    assert "uv install failed" in v.reasons[0]


def test_verdict_without_mutants_falls_back_to_step_a():
    a = StepAResult(ran=True, tests=[_tv("distinguishing", True)])
    assert compute_verdict("fix", a, StepBResult(ran=True, mutants=[]), True).label == "PARTIAL"
    b = StepAResult(ran=True, tests=[_tv("hollow")])
    assert compute_verdict("fix", b, StepBResult(ran=True, mutants=[]), True).label == "UNPROVEN"


def test_verdict_all_tests_broken_is_unproven():
    a = StepAResult(ran=True, tests=[_tv("broken")])
    v = compute_verdict("fix", a, None, True)
    assert v.label == "UNPROVEN"
