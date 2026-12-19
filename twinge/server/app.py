"""Twinge hosted service.

Endpoints:
  GET  /healthz
  GET  /api/allowlist
  POST /runs               {"pr_url": "..."} -> {"id", "status"}
  GET  /runs/{id}          run status + report when finished
  GET  /runs/{id}/events   Server-Sent Events stream of the run's progress
  GET  /queue/{owner}/{repo}  recent runs for a repository, ranked by evidence
  GET  /recent             most recent finished runs

Runs execute in a fresh throwaway Docker container per run (runner=docker) or
in a subprocess (runner=local, for development). Only allowlisted repositories
can be analysed so the service cannot be pointed at arbitrary code.
"""

from __future__ import annotations

import json
import os
import queue
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

PR_RE = re.compile(r"github\.com/([^/]+)/([^/]+)/pull/(\d+)")
HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("TWINGE_DATA_DIR", str(HERE / "data")))
RUNS_DIR = DATA_DIR / "runs"
DB_PATH = DATA_DIR / "twinge.sqlite"
ALLOWLIST_PATH = Path(os.environ.get("TWINGE_ALLOWLIST", str(HERE / "allowlist.json")))
RUNNER = os.environ.get("TWINGE_RUNNER", "docker").lower()
SANDBOX_IMAGE = os.environ.get("TWINGE_SANDBOX_IMAGE", "twinge-sandbox:latest")
RUN_BUDGET_USD = float(os.environ.get("TWINGE_RUN_BUDGET_USD", "0.20"))
DAILY_BUDGET_USD = float(os.environ.get("TWINGE_DAILY_BUDGET_USD", "5.0"))
RATE_LIMIT_PER_HOUR = int(os.environ.get("TWINGE_RATE_LIMIT_PER_HOUR", "12"))
MAX_ACTIVE_RUNS = int(os.environ.get("TWINGE_MAX_ACTIVE_RUNS", "2"))

app = FastAPI(title="Twinge", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_db_lock = threading.RLock()
_queue: "queue.Queue[str]" = queue.Queue()
_events: dict[str, list[dict]] = {}
_events_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _db_lock, _db() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, pr_url TEXT, owner TEXT, repo TEXT, number INTEGER,
                status TEXT, error TEXT, created_at TEXT, finished_at TEXT, report_json TEXT,
                ip TEXT, cost_usd REAL DEFAULT 0
            )"""
        )
        conn.commit()


def allowlist() -> list[str]:
    try:
        data = json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))
        return [str(r).lower() for r in data.get("repos", [])]
    except (OSError, ValueError):
        return []


def _emit(run_id: str, event: dict) -> None:
    with _events_lock:
        _events.setdefault(run_id, []).append(event)


def _row_to_dict(row: sqlite3.Row, include_report: bool = False) -> dict:
    d = {
        "id": row["id"],
        "pr_url": row["pr_url"],
        "owner": row["owner"],
        "repo": row["repo"],
        "number": row["number"],
        "status": row["status"],
        "error": row["error"],
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
    }
    report = None
    if row["report_json"]:
        try:
            report = json.loads(row["report_json"])
        except ValueError:
            report = None
    if report:
        v = report.get("verdict", {})
        d["summary"] = {
            "verdict": v.get("label"),
            "score": v.get("raw_kill_rate", 0.0),
            "reasons": v.get("reasons", []),
            "title": (report.get("target") or {}).get("title", ""),
            "suggested": len((report.get("step_c") or {}).get("suggestions", [])),
            "survivors": v.get("mutants_survived", 0),
            "killed": v.get("mutants_killed", 0),
            "valid": v.get("mutants_valid", 0),
            "total_s": (report.get("timing") or {}).get("total"),
            "cost_usd": (report.get("routing") or {}).get("summary", {}).get("cost_usd", 0),
            "served_models": sorted(((report.get("routing") or {}).get("summary", {}).get("by_model") or {}).keys()),
        }
    if include_report:
        d["report"] = report
    return d


SANDBOX_UID = int(os.environ.get("TWINGE_SANDBOX_UID", "10001"))
MAX_EVENTS_BYTES = 8 * 1024 * 1024
MAX_REPORT_BYTES = 32 * 1024 * 1024


def _safe_read(run_dir: Path, path: Path, max_bytes: int) -> str | None:
    """Read a file the sandbox wrote, refusing symlinks, non-regular files and oversized data."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    if path.is_symlink() or path.resolve().parent != run_dir.resolve():
        return None
    if st.st_size > max_bytes:
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def _spent_today() -> float:
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _db_lock, _db() as conn:
        row = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) AS s FROM runs WHERE created_at LIKE ?", (day + "%",)).fetchone()
        return float(row["s"] or 0)


def _active_count() -> int:
    with _db_lock, _db() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM runs WHERE status IN ('queued','running')").fetchone()
        return int(row["c"])


def _worker() -> None:
    while True:
        run_id = _queue.get()
        try:
            _execute(run_id)
        except Exception as exc:  # noqa: BLE001
            _finish(run_id, "error", None, f"{type(exc).__name__}: {exc}")
        finally:
            _queue.task_done()


def _finish(run_id: str, status: str, report: dict | None, error: str | None = None) -> None:
    cost = 0.0
    if report and isinstance(report.get("routing"), dict):
        cost = float(report["routing"].get("summary", {}).get("cost_usd", 0) or 0)
    with _db_lock, _db() as conn:
        conn.execute(
            "UPDATE runs SET status=?, error=?, finished_at=?, report_json=?, cost_usd=? WHERE id=?",
            (status, error, _now(), json.dumps(report) if report is not None else None, cost, run_id),
        )
        conn.commit()
    _emit(run_id, {"type": "status", "status": status, "error": error})


def _execute(run_id: str) -> None:
    with _db_lock, _db() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return
    with _db_lock, _db() as conn:
        conn.execute("UPDATE runs SET status='running' WHERE id=?", (run_id,))
        conn.commit()
    _emit(run_id, {"type": "status", "status": "running"})
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    # The sandbox container runs as an unprivileged uid; it owns only its own run
    # directory (0700, no world access) and nothing else under the data dir.
    try:
        os.chown(run_dir, SANDBOX_UID, SANDBOX_UID)
    except OSError:
        pass
    try:
        os.chmod(run_dir, 0o700)
    except OSError:
        pass
    out_path = run_dir / "report.json"
    events_path = run_dir / "events.jsonl"
    for p in (out_path, events_path):
        if p.exists():
            p.unlink()

    if RUNNER == "docker":
        # Fresh throwaway container per run. It sees only its own output directory and a
        # READ-ONLY cache volume. The engine process needs FIREWORKS_API_KEY for model
        # calls; pytest subprocesses it spawns run with an allowlisted environment that
        # carries no credentials (see twinge/envs.py clean_env).
        cmd = [
            "docker", "run", "--rm", "--name", f"twinge-{run_id}",
            "--cpus", "4", "--memory", "3g", "--pids-limit", "1024",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--tmpfs", "/tmp:rw,size=2g",
            "-e", "HOME=/tmp",
            "-e", f"TWINGE_RUN_BUDGET_USD={RUN_BUDGET_USD}",
            "-e", "FIREWORKS_API_KEY",
            "-e", "TWINGE_ENV_CACHE=/cache/envs",
            "-e", "TWINGE_REPO_CACHE=/tmp/repos",
            "-e", f"TWINGE_SESSION_ID={run_id}",
            "-v", "twinge_cache:/cache:ro",
            "-v", f"{run_dir}:/runs",
            SANDBOX_IMAGE,
            "python", "-m", "twinge.server.job",
            "--pr-url", row["pr_url"], "--out", "/runs/report.json", "--events", "/runs/events.jsonl",
            "--budget", str(RUN_BUDGET_USD), "--mutants", "12", "--max-suggested", "6", "--workers", "4",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1500)
        stderr_tail = (proc.stderr or "")[-800:]
    else:
        cmd = [
            sys.executable, "-m", "twinge.server.job",
            "--pr-url", row["pr_url"], "--out", str(out_path), "--events", str(events_path),
            "--budget", str(RUN_BUDGET_USD), "--mutants", "12", "--max-suggested", "6", "--workers", "4",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1500)
        stderr_tail = (proc.stderr or "")[-800:]

    # forward events written by the job
    ev_text = _safe_read(run_dir, events_path, MAX_EVENTS_BYTES)
    for line in ev_text.splitlines():
        try:
            _emit(run_id, json.loads(line))
        except ValueError:
            continue
    out_text = _safe_read(run_dir, out_path, MAX_REPORT_BYTES)
    if out_text is not None:
        try:
            data = json.loads(out_text)
        except ValueError:
            _finish(run_id, "error", None, "job wrote an unreadable report")
            return
        if "error" in data and "verdict" not in data:
            _finish(run_id, "error", None, str(data.get("error"))[:500])
        else:
            _finish(run_id, "done", data)
    else:
        _finish(run_id, "error", None, f"job produced no report (exit {proc.returncode}): {stderr_tail}")


@app.on_event("startup")
def _startup() -> None:
    init_db()
    threading.Thread(target=_worker, daemon=True).start()


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "runner": RUNNER, "spent_today_usd": round(_spent_today(), 4), "daily_budget_usd": DAILY_BUDGET_USD}


@app.get("/api/allowlist")
def get_allowlist() -> dict:
    return {"repos": allowlist(), "run_budget_usd": RUN_BUDGET_USD}


@app.post("/runs")
def create_run(payload: dict, request: Request) -> dict:
    pr_url = str(payload.get("pr_url") or "").strip()
    m = PR_RE.search(pr_url)
    if not m:
        raise HTTPException(status_code=400, detail="pr_url must be a GitHub pull request URL")
    owner, repo, number = m.group(1), m.group(2), int(m.group(3))
    if f"{owner}/{repo}".lower() not in allowlist():
        raise HTTPException(status_code=403, detail=f"{owner}/{repo} is not on the hosted demo allowlist. Run Twinge locally or in your own CI for other repositories.")
    ip = (request.client.host if request.client else "?") or "?"
    with _db_lock, _db() as conn:
        hour_ago = datetime.fromtimestamp(time.time() - 3600, timezone.utc).isoformat(timespec="seconds")
        c = conn.execute("SELECT COUNT(*) AS c FROM runs WHERE ip=? AND created_at>=?", (ip, hour_ago)).fetchone()["c"]
        if c >= RATE_LIMIT_PER_HOUR:
            raise HTTPException(status_code=429, detail="rate limit: too many runs from this address, try again later")
        # No reuse by URL alone: a pull request's head commit can change, and a report
        # is only valid for the exact head commit it was computed on.
        if _active_count() >= MAX_ACTIVE_RUNS:
            raise HTTPException(status_code=429, detail="the demo is busy right now, try again in a minute")
        if _spent_today() >= DAILY_BUDGET_USD:
            raise HTTPException(status_code=503, detail="the demo reached its daily budget; try again tomorrow (UTC) or run Twinge locally")
        run_id = uuid.uuid4().hex[:12]
        conn.execute(
            "INSERT INTO runs (id, pr_url, owner, repo, number, status, created_at, ip) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, pr_url, owner, repo, number, "queued", _now(), ip),
        )
        conn.commit()
    _queue.put(run_id)
    return {"id": run_id, "status": "queued"}


@app.get("/runs/{run_id}")
def get_run(run_id: str) -> dict:
    with _db_lock, _db() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="run not found")
    return _row_to_dict(row, include_report=True)


@app.get("/runs/{run_id}/events")
def run_events(run_id: str, request: Request) -> StreamingResponse:
    def gen() -> Iterator[str]:
        sent = 0
        last_keepalive = time.time()
        while True:
            with _events_lock:
                items = list(_events.get(run_id, []))
            while sent < len(items):
                yield f"data: {json.dumps(items[sent], ensure_ascii=False)}\n\n"
                sent += 1
            if items and items[-1].get("type") == "status" and items[-1].get("status") in ("done", "error"):
                break
            # also stop when the DB says finished (events may have been lost across restarts)
            if time.time() - last_keepalive > 5:
                last_keepalive = time.time()
                with _db_lock, _db() as conn:
                    row = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
                if row is None or row["status"] in ("done", "error"):
                    with _events_lock:
                        items = list(_events.get(run_id, []))
                    while sent < len(items):
                        yield f"data: {json.dumps(items[sent], ensure_ascii=False)}\n\n"
                        sent += 1
                    yield f"data: {json.dumps({'type': 'status', 'status': row['status'] if row else 'error'})}\n\n"
                    break
                yield ": keepalive\n\n"
            time.sleep(0.3)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/queue/{owner}/{repo}")
def repo_queue(owner: str, repo: str, limit: int = 30) -> dict:
    with _db_lock, _db() as conn:
        rows = conn.execute(
            "SELECT * FROM runs WHERE lower(owner)=lower(?) AND lower(repo)=lower(?) ORDER BY created_at DESC LIMIT ?",
            (owner, repo, limit),
        ).fetchall()
    items = [_row_to_dict(r) for r in rows]
    order = {"PROVEN": 0, "PARTIAL": 1, "UNPROVEN": 2, "COULD_NOT_RUN": 3}
    items.sort(key=lambda d: (order.get((d.get("summary") or {}).get("verdict"), 4), -((d.get("summary") or {}).get("score") or 0)))
    return {"owner": owner, "repo": repo, "items": items}


@app.get("/recent")
def recent(limit: int = 12) -> dict:
    with _db_lock, _db() as conn:
        rows = conn.execute("SELECT * FROM runs WHERE status='done' ORDER BY finished_at DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [_row_to_dict(r) for r in rows]}
