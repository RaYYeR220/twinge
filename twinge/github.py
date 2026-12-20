"""GitHub helpers: locate a pull request's commits, read its metadata, render reviews."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from .engine import Target

PR_URL_RE = re.compile(r"github\.com/([^/]+)/([^/]+)/pull/(\d+)")
API = "https://api.github.com"


def parse_pr_url(url: str) -> tuple[str, str, int]:
    m = PR_URL_RE.search(url.strip())
    if not m:
        raise ValueError(f"not a GitHub pull request URL: {url}")
    return m.group(1), m.group(2), int(m.group(3))


def _token() -> str | None:
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        return tok
    gh = shutil.which("gh")
    if not gh:
        return None
    try:
        out = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=15)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def api_get(path: str, token: str | None = None) -> Any:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "twinge"}
    tok = token or _token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    resp = httpx.get(f"{API}{path}", headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.json()


def fetch_pr_meta(owner: str, repo: str, number: int, token: str | None = None) -> dict:
    return api_get(f"/repos/{owner}/{repo}/pulls/{number}", token)


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=600)
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr[:400]}")
    return proc


def repo_cache_dir(owner: str, repo: str, cache_root: str | Path | None = None) -> Path:
    root = Path(cache_root) if cache_root else Path.home() / ".twinge" / "repos"
    return root / f"{owner}__{repo}"


def ensure_clone(owner: str, repo: str, cache_root: str | Path | None = None, update: bool = True) -> Path:
    dest = repo_cache_dir(owner, repo, cache_root)
    if (dest / ".git").exists():
        if update:
            _git(dest, "fetch", "-q", "--prune", "origin", check=False)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "-q", "--filter=blob:none", "--no-checkout", f"https://github.com/{owner}/{repo}.git", str(dest)],
        capture_output=True,
        timeout=900,
        check=True,
    )
    return dest


def prepare_pr(url: str, cache_root: str | Path | None = None, token: str | None = None) -> Target:
    owner, repo, number = parse_pr_url(url)
    clone = ensure_clone(owner, repo, cache_root)
    head_ref = f"refs/twinge/pr-{number}"
    _git(clone, "fetch", "-q", "--force", "origin", f"pull/{number}/head:{head_ref}")
    meta: dict = {}
    try:
        meta = fetch_pr_meta(owner, repo, number, token)
    except Exception:
        meta = {}
    base_ref = f"origin/{(meta.get('base') or {}).get('ref', 'main')}"
    base_sha = (meta.get("base") or {}).get("sha") or ""
    if base_sha:
        have = _git(clone, "cat-file", "-e", f"{base_sha}^{{commit}}", check=False)
        if have.returncode != 0:
            _git(clone, "fetch", "-q", "origin", base_sha, check=False)
            have = _git(clone, "cat-file", "-e", f"{base_sha}^{{commit}}", check=False)
        if have.returncode != 0:
            base_sha = ""
    if not base_sha:
        _git(clone, "fetch", "-q", "origin", (meta.get("base") or {}).get("ref", "main"), check=False)
    return Target(
        kind="pr",
        repo_path=str(clone),
        base_ref=base_ref,
        head_ref=head_ref,
        title=str(meta.get("title") or ""),
        body=str(meta.get("body") or ""),
        url=f"https://github.com/{owner}/{repo}/pull/{number}",
        owner=owner,
        repo=repo,
        number=number,
        author=str(((meta.get("user") or {}).get("login")) or ""),
        base_sha=base_sha,
    )


VERDICT_TITLES = {
    "PROVEN": "Twinge: the tests pin this change",
    "PARTIAL": "Twinge: the tests only partly pin this change",
    "UNPROVEN": "Twinge: the tests do not prove this change",
    "COULD_NOT_RUN": "Twinge: could not run this pull request's tests",
}


def _badge(label: str) -> str:
    return {"PROVEN": "✅ PROVEN", "PARTIAL": "🟡 PARTIAL", "UNPROVEN": "🔴 UNPROVEN", "COULD_NOT_RUN": "⚪ COULD NOT RUN"}.get(label, label)


def render_review(report: dict) -> dict:
    """Render a Twinge report as a GitHub review: summary body + suggestion comments."""
    v = report.get("verdict", {})
    label = v.get("label", "COULD_NOT_RUN")
    target = report.get("target", {})
    lines: list[str] = []
    lines.append(f"## {_badge(label)}")
    lines.append("")
    lines.append("Twinge runs a pull request's tests instead of reading them: the PR's new tests run against the old code, realistic bugs are planted in the changed lines, and a missing test is only suggested after it has been run and seen to pass on the PR and fail on a bug.")
    lines.append("")
    if v.get("reasons"):
        lines.append("**What the runs showed**")
        for r in v["reasons"]:
            lines.append(f"- {r}")
        lines.append("")
    sa = report.get("step_a", {})
    tests = sa.get("tests") or []
    if tests:
        lines.append("**The PR's own tests**")
        lines.append("")
        lines.append("| Test | On the PR | On the old code | Meaning |")
        lines.append("|---|---|---|---|")
        meaning = {
            "distinguishing": "fails without the change: pins the behaviour",
            "hollow": "passes with and without the change: hollow",
            "new_api": "only exercises the new API (Import/Attribute/TypeError)",
            "preserved": "passes on both: refactor",
            "flaky": "flaky on the PR",
            "broken": "fails on the PR itself",
            "skipped": "skipped",
            "not_run": "not run",
        }
        for t in tests:
            name = t["nodeid"].split("::")[-1]
            lines.append(f"| `{name}` | {t.get('head', '')} | {t.get('probe') or '-'} | {meaning.get(t.get('kind', ''), t.get('kind', ''))} |")
        lines.append("")
    sb = report.get("step_b", {})
    if sb.get("ran"):
        lines.append(f"**Planted bugs**: {sb.get('killed', 0)} of {sb.get('mutants_valid', 0)} caught ({sb.get('raw_kill_rate', 0):.0%}), {sb.get('survived', 0)} survived, {sb.get('mutants_invalid', 0)} rejected before running.")
        lines.append("")
    sc = report.get("step_c", {})
    sugg = sc.get("suggestions") or []
    if sugg:
        n_mut = len([s for s in sugg if s.get("basis", "kills-mutant") == "kills-mutant"])
        n_diff = len(sugg) - n_mut
        parts = []
        if n_mut:
            parts.append(f"{n_mut} that fail when a planted bug is applied")
        if n_diff:
            parts.append(f"{n_diff} that fail on the old code (no test in this PR distinguishes the change)")
        lines.append(f"**Missing tests**: {len(sugg)} verified test{'s' if len(sugg) != 1 else ''} suggested below — " + "; ".join(parts) + ". Each one was run on this PR three times before being kept.")
        lines.append("")
    rt = report.get("routing", {}).get("summary", {})
    if rt:
        models = ", ".join(f"{name} ×{info['calls']}" for name, info in rt.get("by_model", {}).items())
        timing = report.get("timing", {}).get("total", 0)
        lines.append(f"<sub>Routed by Fireworks Nexus Auto: {models}. {timing:.0f}s total, ${rt.get('cost_usd', 0):.4f}.</sub>")
    comments: list[dict] = []
    for s in sugg:
        if s.get("basis") == "distinguishes-change":
            text = "Twinge: no test in this pull request fails when the change is reverted. This test pins the change itself. Verified: passes on this PR 3×, fails on the old code."
        else:
            text = f"Twinge: this test pins a behaviour nothing in the suite checked (planted bug `{s['target_mutant']}` survived). Verified: passes on this PR 3×, fails with the bug applied."
        comments.append(
            {
                "path": s["file"],
                "line": s.get("insert_after_line") or 1,
                "side": "RIGHT",
                "body": f"{text}\n\n{s['suggestion_block']}",
            }
        )
    return {"title": VERDICT_TITLES.get(label, "Twinge report"), "body": "\n".join(lines), "comments": comments}


def post_review(owner: str, repo: str, number: int, review: dict, token: str | None = None, commit_id: str | None = None) -> dict:
    """Create a COMMENT review on the pull request. Falls back to a body-only review on 422."""
    tok = token or _token()
    if not tok:
        raise RuntimeError("no GitHub token available to post the review")
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {tok}", "User-Agent": "twinge"}
    url = f"{API}/repos/{owner}/{repo}/pulls/{number}/reviews"
    payload: dict[str, Any] = {"event": "COMMENT", "body": review["body"]}
    if commit_id:
        payload["commit_id"] = commit_id
    if review.get("comments"):
        payload["comments"] = review["comments"]
    resp = httpx.post(url, headers=headers, json=payload, timeout=30)
    if resp.status_code == 422 and review.get("comments"):
        payload.pop("comments", None)
        resp = httpx.post(url, headers=headers, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json()


def request_remote_run(server: str, pr_url: str, timeout_s: float = 900.0, poll_s: float = 3.0, token: str | None = None) -> dict:
    """Ask a Twinge server to analyse a pull request and wait for the report."""
    import time

    headers = {"User-Agent": "twinge-action"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    base = server.rstrip("/")
    resp = httpx.post(f"{base}/runs", json={"pr_url": pr_url}, headers=headers, timeout=30)
    resp.raise_for_status()
    run = resp.json()
    run_id = run["id"]
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(poll_s)
        r = httpx.get(f"{base}/runs/{run_id}", headers=headers, timeout=30)
        r.raise_for_status()
        data = r.json()
        if data.get("status") in ("done", "error"):
            if data.get("status") == "error":
                raise RuntimeError(f"remote run failed: {data.get('error')}")
            return data["report"]
    raise TimeoutError("remote run did not finish in time")


def render_summary_md(report: dict) -> str:
    """Human-readable summary for the terminal."""
    v = report.get("verdict", {})
    t = report.get("target", {})
    out = [f"Twinge — {t.get('url') or t.get('title') or 'local branch'}", f"Verdict: {v.get('label')} (kill rate {v.get('raw_kill_rate', 0):.0%})"]
    for r in v.get("reasons", []):
        out.append(f"  - {r}")
    for s in report.get("step_c", {}).get("suggestions", []):
        out.append(f"  suggested test {s['test_name']} in {s['file']} (kills {s['target_mutant']})")
    rt = report.get("routing", {}).get("summary", {})
    if rt:
        out.append(f"  routing: {rt.get('calls')} calls, ${rt.get('cost_usd', 0):.4f}, models {', '.join(rt.get('by_model', {}))}")
    return "\n".join(out)
