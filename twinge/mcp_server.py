"""Twinge MCP server (stdio): let a coding agent check its own tests before opening a PR.

Tools:
  check_tests            run Twinge on the current branch against its base branch
  get_report             return the last saved report
  apply_suggested_tests  append the verified missing tests to the working tree

Zero dependencies: speaks newline-delimited JSON-RPC 2.0 (MCP stdio transport).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __version__

PROTOCOL_VERSION = "2024-11-05"
LAST_REPORT = Path.home() / ".twinge" / "last-report.json"

TOOLS = [
    {
        "name": "check_tests",
        "description": "Check whether the current branch's tests prove its change. Runs the branch's new tests on the base code, plants realistic bugs in the changed lines, and writes missing tests that are verified by running them. Returns a verdict (PROVEN / PARTIAL / UNPROVEN), the surviving bugs and verified suggested tests.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "repository path (default: current directory)"},
                "base": {"type": "string", "description": "base branch or ref (default: auto-detect main/master)"},
                "mutants": {"type": "integer", "description": "how many planted bugs to ask for (default 12)"},
                "max_suggested": {"type": "integer", "description": "maximum missing tests to write and verify (default 6)"},
            },
        },
    },
    {
        "name": "get_report",
        "description": "Return the last Twinge report produced by check_tests (verdict, tests, planted bugs, suggested tests, routing ledger).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "apply_suggested_tests",
        "description": "Append the verified suggested tests from the last report to their test files in the working tree.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "repository path (default: current directory)"}},
        },
    },
]


def _text(payload: Any, is_error: bool = False) -> dict:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=1, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _tool_check_tests(args: dict) -> dict:
    from .engine import EngineOptions, Target, run
    from .github import render_summary_md

    repo = Path(args.get("path") or ".").resolve()
    base = args.get("base")
    if not base:
        for cand in ("origin/main", "origin/master", "main", "master"):
            if subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", cand], capture_output=True).returncode == 0:
                base = cand
                break
    if not base:
        return _text("could not find a base branch; pass base explicitly", is_error=True)
    title = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%s", "HEAD"], capture_output=True, text=True).stdout.strip()
    target = Target(kind="local", repo_path=str(repo), base_ref=base, head_ref="HEAD", title=title)
    options = EngineOptions(mutants=int(args.get("mutants") or 12), max_suggested=int(args.get("max_suggested") or 6))
    report = run(target, options)
    LAST_REPORT.parent.mkdir(parents=True, exist_ok=True)
    LAST_REPORT.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return _text(render_summary_md(report) + "\n\nFull report saved; call get_report or apply_suggested_tests.")


def _tool_get_report() -> dict:
    if not LAST_REPORT.exists():
        return _text("no report yet: call check_tests first", is_error=True)
    return _text(json.loads(LAST_REPORT.read_text(encoding="utf-8")))


def _tool_apply(args: dict) -> dict:
    if not LAST_REPORT.exists():
        return _text("no report yet: call check_tests first", is_error=True)
    report = json.loads(LAST_REPORT.read_text(encoding="utf-8"))
    repo = Path(args.get("path") or ".").resolve()
    by_file: dict[str, list[str]] = {}
    for s in report.get("step_c", {}).get("suggestions", []):
        by_file.setdefault(s["file"], []).append(s["code"].rstrip("\n"))
    if not by_file:
        return _text("the last report has no verified suggested tests")
    written = []
    for rel, codes in by_file.items():
        path = repo / rel
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(existing.rstrip("\n") + "\n\n\n" + "\n\n\n".join(codes) + "\n", encoding="utf-8")
        written.append(f"{rel}: {len(codes)} test(s)")
    return _text("applied: " + "; ".join(written))


def handle(request: dict) -> dict | None:
    """Handle one JSON-RPC message. Returns the response, or None for notifications."""
    method = request.get("method")
    req_id = request.get("id")
    params = request.get("params") or {}
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}}, "serverInfo": {"name": "twinge", "version": __version__}}}
    if method in ("notifications/initialized", "initialized") or (method or "").startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "check_tests":
                result = _tool_check_tests(args)
            elif name == "get_report":
                result = _tool_get_report()
            elif name == "apply_suggested_tests":
                result = _tool_apply(args)
            else:
                result = _text(f"unknown tool: {name}", is_error=True)
        except Exception as exc:  # noqa: BLE001
            result = _text(f"{type(exc).__name__}: {exc}", is_error=True)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    if req_id is None:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"method not found: {method}"}}


def serve() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        response = handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
