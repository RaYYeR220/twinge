import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TWINGE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TWINGE_RUNNER", "local")
    monkeypatch.setenv("TWINGE_ALLOWLIST", str(tmp_path / "allow.json"))
    (tmp_path / "allow.json").write_text('{"repos": ["acme/widget"]}', encoding="utf-8")
    import twinge.server.app as app_mod

    app_mod = importlib.reload(app_mod)
    app_mod.DATA_DIR = tmp_path / "data"
    app_mod.RUNS_DIR = tmp_path / "data" / "runs"
    app_mod.DB_PATH = tmp_path / "data" / "twinge.sqlite"
    app_mod.ALLOWLIST_PATH = tmp_path / "allow.json"
    app_mod._events.clear()
    with TestClient(app_mod.app) as c:
        yield c, app_mod


def test_rejects_non_github_url_and_non_allowlisted_repo(client):
    c, _ = client
    assert c.post("/runs", json={"pr_url": "https://example.com/x"}).status_code == 400
    r = c.post("/runs", json={"pr_url": "https://github.com/evil/repo/pull/1"})
    assert r.status_code == 403
    assert "allowlist" in r.json()["detail"]


def test_queue_ranks_proven_first_and_reports_summary(client):
    c, mod = client
    reports = {
        "a": {"verdict": {"label": "UNPROVEN", "raw_kill_rate": 0.1, "reasons": ["hollow"]}, "target": {"title": "a"}},
        "b": {"verdict": {"label": "PROVEN", "raw_kill_rate": 0.9, "reasons": ["ok"]}, "target": {"title": "b"}, "step_b": {"mutants_valid": 10, "mutants_killed": 9, "mutants_survived": 1}, "timing": {"total": 30}, "routing": {"summary": {"cost_usd": 0.02, "by_model": {"m": {"calls": 3}}}}},
        "c": {"verdict": {"label": "PARTIAL", "raw_kill_rate": 0.6, "reasons": ["part"]}, "target": {"title": "c"}},
    }
    with mod._db_lock, mod._db() as conn:
        for rid, rep in reports.items():
            conn.execute(
                "INSERT INTO runs (id, pr_url, owner, repo, number, status, created_at, finished_at, report_json, ip, cost_usd) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (rid, f"https://github.com/acme/widget/pull/{rid}", "acme", "widget", 1, "done", "2026-12-19T15:00:00+00:00", "2026-12-19T15:01:00+00:00", __import__("json").dumps(rep), "1.1.1.1", 0.02),
            )
        conn.commit()
    q = c.get("/queue/acme/widget").json()["items"]
    assert [i["id"] for i in q] == ["b", "c", "a"]
    assert q[0]["summary"]["verdict"] == "PROVEN" and q[0]["summary"]["served_models"] == ["m"]
    run = c.get("/runs/b").json()
    assert run["report"]["verdict"]["label"] == "PROVEN"
    assert c.get("/runs/zzz").status_code == 404
    assert c.get("/healthz").json()["ok"] is True
