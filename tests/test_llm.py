import json

import httpx
import pytest

from twinge.llm import Budget, LLMClient, extract_json, ledger_summary


def make_transport(responses):
    """Return an httpx.MockTransport that replays the given responses in order."""
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer test-key"
        assert request.headers["x-fireworks-session-id"]
        if not queue:
            raise AssertionError("unexpected extra request")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.MockTransport(handler)


def ok_response(content="{}", model="deepseek-v4p1-flash-1214-ultrafast", cost=0.001, reasoning=100):
    return httpx.Response(
        200,
        headers={"x-firerouter-served-model": model, "x-firerouter-trace-id": "trace-1"},
        json={
            "model": model,
            "choices": [{"message": {"content": content}}],
            "usage": {
                "prompt_tokens": 50,
                "completion_tokens": 200,
                "cost": cost,
                "completion_tokens_details": {"reasoning_tokens": reasoning},
            },
        },
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        ('{"a": 1}', {"a": 1}),
        ('```json\n{"a": 2}\n```', {"a": 2}),
        ('Here you go: {"a": 3} thanks', {"a": 3}),
        ("[1, 2, 3]", [1, 2, 3]),
        ("no json here", None),
        ("", None),
    ],
)
def test_extract_json(text, expected):
    assert extract_json(text) == expected


async def test_complete_records_served_model_cost_and_trace():
    transport = make_transport([ok_response('{"x": 1}', cost=0.0025)])
    client = LLMClient(api_key="test-key", budget=Budget(cap_usd=1.0), transport=transport)
    result = await client.complete("sys", "user", purpose="mutants")
    assert result.ok
    assert result.parsed == {"x": 1}
    rec = result.record
    assert rec.served_model == "deepseek-v4p1-flash-1214-ultrafast"
    assert rec.cost_usd == pytest.approx(0.0025)
    assert rec.trace_id == "trace-1"
    assert rec.reasoning_tokens == 100
    assert rec.purpose == "mutants"
    assert client.budget.spent_usd == pytest.approx(0.0025)


async def test_budget_guard_blocks_calls_when_exhausted():
    transport = make_transport([ok_response(cost=0.6), ok_response(cost=0.6)])
    client = LLMClient(api_key="test-key", budget=Budget(cap_usd=0.5), transport=transport)
    first = await client.complete("s", "u", purpose="a")
    assert first.ok
    second = await client.complete("s", "u", purpose="b")
    assert not second.ok
    assert second.error == "budget_stopped"
    assert second.record.status == "budget_stopped"
    assert len(client.records) == 2


async def test_retries_on_server_error_then_succeeds():
    transport = make_transport([httpx.Response(503, text="busy"), ok_response()])
    client = LLMClient(api_key="test-key", max_retries=2, transport=transport)
    result = await client.complete("s", "u", purpose="p")
    assert result.ok


async def test_gives_up_after_retries_and_reports_error():
    transport = make_transport([httpx.Response(500, text="x"), httpx.Response(500, text="x"), httpx.Response(500, text="x")])
    client = LLMClient(api_key="test-key", max_retries=2, transport=transport, fallback_model=None)
    result = await client.complete("s", "u", purpose="p")
    assert not result.ok
    assert result.record.status == "error"
    assert "500" in result.error


async def test_json_mode_falls_back_when_rejected():
    rejected = httpx.Response(400, text="response_format is not supported")
    transport = make_transport([rejected, ok_response('{"ok": true}')])
    client = LLMClient(api_key="test-key", transport=transport)
    result = await client.complete("s", "u", purpose="p", json_mode=True)
    assert result.ok
    assert result.parsed == {"ok": True}


def test_budget_ledger_persists_across_instances(tmp_path):
    from twinge.llm import CallRecord

    ledger = tmp_path / "ledger.jsonl"
    b1 = Budget(cap_usd=1.0, ledger_path=ledger)
    b1.add(CallRecord("1", "p", "auto", "m", 1.0, 1, 1, 0, 0.25, None, "ok"))
    b2 = Budget(cap_usd=1.0, ledger_path=ledger)
    assert b2.spent_usd == pytest.approx(0.25)
    assert b2.remaining_usd == pytest.approx(0.75)


def test_ledger_summary_groups_by_served_model():
    from twinge.llm import CallRecord

    recs = [
        CallRecord("1", "p", "auto", "glm-5p3", 1.0, 1, 1, 0, 0.1, None, "ok"),
        CallRecord("2", "p", "auto", "glm-5p3", 1.0, 1, 1, 0, 0.2, None, "ok"),
        CallRecord("3", "p", "auto", None, 1.0, 0, 0, 0, 0.0, None, "error"),
    ]
    summary = ledger_summary(recs)
    assert summary["calls"] == 3
    assert summary["ok"] == 2
    assert summary["by_model"]["glm-5p3"]["calls"] == 2
    assert summary["by_model"]["glm-5p3"]["cost_usd"] == pytest.approx(0.3)


async def test_truncated_auto_call_falls_back_to_pinned_model():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["model"] == "auto":
            return httpx.Response(200, headers={"x-firerouter-served-model": "deepseek-ultrafast"}, json={
                "model": "deepseek-ultrafast", "choices": [{"finish_reason": "length", "message": {"content": '{"mutants": ['}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 100, "cost": 0.01, "completion_tokens_details": {"reasoning_tokens": 100}},
            })
        return httpx.Response(200, headers={"x-firerouter-served-model": "glm-5p3"}, json={
            "model": "glm-5p3", "choices": [{"finish_reason": "stop", "message": {"content": '{"mutants": [{"id": 1}]}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20, "cost": 0.001},
        })

    client = LLMClient(api_key="test-key", model="auto", budget=Budget(cap_usd=1.0), transport=httpx.MockTransport(handler))
    result = await client.complete("s", "u", purpose="mutants")
    assert result.ok and result.parsed == {"mutants": [{"id": 1}]}
    assert result.record.requested_model == "glm-latest" and result.record.purpose == "mutants+fallback"
    assert [r.purpose for r in client.records] == ["mutants", "mutants+fallback"]
    assert client.budget.spent_usd == pytest.approx(0.011)


async def test_pinned_model_has_no_fallback():
    transport = make_transport([httpx.Response(200, headers={"x-firerouter-served-model": "glm-5p3"}, json={
        "model": "glm-5p3", "choices": [{"finish_reason": "length", "message": {"content": "{"}}], "usage": {"cost": 0.001},
    })])
    client = LLMClient(api_key="test-key", model="glm-latest", transport=transport)
    assert client.fallback_model is None
    result = await client.complete("s", "u", purpose="p")
    assert result.truncated and result.parsed is None
