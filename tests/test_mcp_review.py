from twinge.github import parse_pr_url, render_review
from twinge.mcp_server import TOOLS, handle
from twinge.step_c import format_suggestion_block


def _report():
    return {
        "target": {"url": "https://github.com/o/r/pull/1", "head_sha": "abc"},
        "verdict": {"label": "UNPROVEN", "raw_kill_rate": 0.25, "reasons": ["every new test passes on the old code"]},
        "step_a": {"tests": [{"nodeid": "tests/test_x.py::test_a", "head": "passed", "probe": "passed", "kind": "hollow"}]},
        "step_b": {"ran": True, "killed": 1, "mutants_valid": 4, "survived": 3, "raw_kill_rate": 0.25, "mutants_invalid": 0},
        "step_c": {"suggestions": [{"file": "tests/test_x.py", "insert_after_line": 10, "target_mutant": "m2", "test_name": "test_b", "code": "def test_b():\n    assert f(1) == 2\n", "suggestion_block": format_suggestion_block("    assert True", "def test_b():\n    assert f(1) == 2\n")}]},
        "routing": {"summary": {"by_model": {"deepseek-v4p1-flash-1214-ultrafast": {"calls": 5, "cost_usd": 0.01}}, "cost_usd": 0.01}},
        "timing": {"total": 42.0},
    }


def test_render_review_has_verdict_badge_and_suggestion_comment():
    review = render_review(_report())
    assert "UNPROVEN" in review["body"]
    assert "hollow" in review["body"]
    assert "1 of 4" in review["body"]
    (c,) = review["comments"]
    assert c["path"] == "tests/test_x.py" and c["line"] == 10 and c["side"] == "RIGHT"
    assert "```suggestion" in c["body"]


def test_suggestion_fence_grows_when_code_contains_backticks():
    block = format_suggestion_block("x = 1", 'def test_c():\n    s = """```"""\n    assert s')
    assert block.startswith("````suggestion") and block.endswith("````")


def test_parse_pr_url():
    assert parse_pr_url("https://github.com/pallets/click/pull/3912") == ("pallets", "click", 3912)


def test_mcp_initialize_list_and_unknown_tool():
    init = handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "twinge"
    assert handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    listed = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in listed["result"]["tools"]]
    assert names == ["check_tests", "get_report", "apply_suggested_tests"]
    assert set(TOOLS[0]["inputSchema"]["properties"]) >= {"path", "base", "mutants", "max_suggested"}
    bad = handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope", "arguments": {}}})
    assert bad["result"]["isError"] is True
    missing = handle({"jsonrpc": "2.0", "id": 4, "method": "bogus/method"})
    assert missing["error"]["code"] == -32601
