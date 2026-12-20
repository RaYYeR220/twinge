import json

import httpx

from twinge.engine import EngineOptions, Target, run
from twinge.llm import Budget, LLMClient
from tests.test_repo_envs import make_repo

MUTANTS = {
    "mutants": [
        {
            "file": "calc/calc.py",
            "line": 11,
            "original": "pct = clamp(pct, 0, 100)",
            "replacement": "pct = clamp(pct, 0, 99)",
            "bug_class": "off-by-one",
            "rationale": "caps the discount at 99 percent",
        },
        {
            "file": "calc/calc.py",
            "line": 7,
            "original": "return max(lo, min(value, hi))",
            "replacement": "return min(value, hi)",
            "bug_class": "dropped-lower-bound",
            "rationale": "values below lo are no longer raised to lo",
        },
        {
            "file": "calc/calc.py",
            "line": 3,
            "original": "this line does not exist",
            "replacement": "whatever",
            "bug_class": "bogus",
            "rationale": "should be rejected as invalid",
        },
    ]
}

SUGGESTED = {
    "test_name": "test_clamp_lower_bound",
    "code": "def test_clamp_lower_bound():\n    from calc.calc import clamp\n    assert clamp(-5, 0, 10) == 0\n",
}


def make_fake_llm():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        user = body["messages"][-1]["content"]
        if "Classify the pull request" in user:
            content = {"intent": "fix", "reason": "caps discount percentage"}
        elif "Propose" in user and "mutants" in user.lower():
            content = MUTANTS
        elif "semantically EQUIVALENT" in user:
            content = {"judgments": [{"id": "m2", "equivalent": "no", "reason": "different return for negative input"}]}
        elif "A mutant survived" in user:
            content = SUGGESTED
        elif "No test in this pull request fails" in user:
            content = {"tests": [{"test_name": "test_discount_caps_at_full", "code": "def test_discount_caps_at_full():\n    from calc.calc import discount\n    assert discount(100, 150) == 0\n"}]}
        elif "did not meet the requirement" in user and "old code" in user:
            content = {"test_name": "test_discount_caps_at_full", "code": "def test_discount_caps_at_full():\n    from calc.calc import discount\n    assert discount(100, 150) == 0\n"}
        elif "did not meet the requirement" in user:
            content = SUGGESTED
        else:
            content = {}
        return httpx.Response(
            200,
            headers={"x-firerouter-served-model": "fake-model", "x-firerouter-trace-id": "t"},
            json={
                "model": "fake-model",
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "cost": 0.001},
            },
        )

    return LLMClient(api_key="test-key", budget=Budget(cap_usd=5.0), transport=httpx.MockTransport(handler))


def test_engine_end_to_end_on_fixture(tmp_path):
    repo, base, head = make_repo(tmp_path)
    target = Target(kind="local", repo_path=str(repo.path), base_ref=base, head_ref=head, title="Clamp discount percentage to 0..100")
    options = EngineOptions(env_cache=str(tmp_path / "envcache"), workdir=str(tmp_path / "work"), mutants=5, max_suggested=3, workers=2, llm=make_fake_llm())
    events = []
    report = run(target, options, on_event=events.append)

    assert report["schema"] == "twinge.report/v1"
    assert report["target"]["intent"] == "fix"

    tests = {t["nodeid"].split("::")[-1]: t for t in report["step_a"]["tests"]}
    assert tests["test_discount_over_100_is_free"]["kind"] == "distinguishing"
    assert tests["test_discount_over_100_is_free"]["distinguishes"] is True
    assert tests["test_discount_over_100_is_free"]["probe"] == "failed"
    assert tests["test_discount_over_100_is_free"]["probe_failure"] == "assertion"
    assert tests["test_clamp_returns_number"]["kind"] == "new_api"

    sb = report["step_b"]
    assert sb["ran"] and sb["mutants_valid"] == 2 and sb["mutants_invalid"] == 1
    by_id = {m["id"]: m for m in sb["mutants"]}
    assert by_id["m1"]["outcome"] == "killed" and by_id["m1"]["survived"] is False
    assert any("test_discount_over_100_is_free" in k for k in by_id["m1"]["killed_by"])
    assert by_id["m2"]["outcome"] == "survived"
    assert by_id["m3"]["status"] == "invalid"

    sc = report["step_c"]
    assert sc["verified"] == 1
    s = sc["suggestions"][0]
    assert s["target_mutant"] == "m2"
    assert s["passes_head_runs"] == 3 and s["fails_target_mutant"] is True
    assert s["fails_on_probe"] is True
    assert "```suggestion" in s["suggestion_block"]
    assert "test_clamp_lower_bound" in s["suggestion_block"]

    v = report["verdict"]
    assert v["label"] == "PARTIAL"
    assert v["raw_kill_rate"] == 0.5
    assert v["distinguishing_tests"] == 1
    assert v["new_api_tests"] == 1

    routing = report["routing"]
    assert routing["summary"]["calls"] >= 4
    assert routing["summary"]["by_model"]["fake-model"]["calls"] >= 4
    assert report["timing"]["total"] > 0
    assert any(e.get("stage") == "verdict" for e in events)


HOLLOW_TEST = """from calc.calc import add, discount


def test_add():
    assert add(2, 3) == 5


def test_discount_returns_number():
    assert isinstance(discount(100, 150), (int, float))
"""


def test_engine_writes_change_pinning_test_when_pr_tests_are_hollow(tmp_path):
    import subprocess

    repo, base, head = make_repo(tmp_path)
    r = repo.path
    subprocess.run(["git", "-C", str(r), "checkout", "-q", "pr"], check=True)
    (r / "tests" / "test_calc.py").write_text(HOLLOW_TEST, encoding="utf-8")
    subprocess.run(["git", "-C", str(r), "-c", "user.name=T", "-c", "user.email=t@e.x", "commit", "-qam", "hollow tests only"], check=True)
    hollow_head = subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    target = Target(kind="local", repo_path=str(r), base_ref=base, head_ref=hollow_head, title="Cap discount percentage")
    options = EngineOptions(env_cache=str(tmp_path / "envcache"), workdir=str(tmp_path / "work"), mutants=5, max_suggested=3, workers=2, llm=make_fake_llm())
    report = run(target, options)
    kinds = {t["kind"] for t in report["step_a"]["tests"]}
    assert "distinguishing" not in kinds and "hollow" in kinds
    sc = report["step_c"]
    assert sc["diff_tests"] >= 1
    diff_sugg = [s for s in sc["suggestions"] if s["basis"] == "distinguishes-change"]
    assert diff_sugg and diff_sugg[0]["test_name"] == "test_discount_caps_at_full"
    assert diff_sugg[0]["fails_on_probe"] is True and diff_sugg[0]["passes_head_runs"] == 3
    assert "```suggestion" in diff_sugg[0]["suggestion_block"]
