"""GitHub Action entry point.

local mode  (pull_request, SAME-REPOSITORY PRs only): runs the engine in this
            job with FIREWORKS_API_KEY from repository secrets, then posts the
            review. Refuses to run when the triggering event is
            pull_request_target or the PR head comes from a fork: those must
            use remote mode so untrusted code never meets repository secrets.
remote mode (pull_request_target, fork PRs): never checks out pull request
            code; asks a Twinge server to analyse the PR and posts the review
            with this job's own token.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from twinge.github import parse_pr_url, post_review, render_review, request_remote_run  # noqa: E402


def _truthy(v: str) -> bool:
    return v.strip().lower() in ("1", "true", "yes", "on")


def _event() -> dict:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if event_path and Path(event_path).exists():
        try:
            return json.loads(Path(event_path).read_text(encoding="utf-8"))
        except ValueError:
            return {}
    return {}


def _pr_url(event: dict) -> str:
    url = os.environ.get("TWINGE_PR_URL", "").strip()
    if url:
        return url
    pr = event.get("pull_request") or {}
    if pr.get("html_url"):
        return pr["html_url"]
    raise SystemExit("twinge action: no pull request URL (set pr-url or run on a pull_request event)")


def _refuse_unsafe_local(event: dict) -> None:
    """Local mode runs PR code next to repository secrets: only same-repo PRs may use it."""
    name = os.environ.get("GITHUB_EVENT_NAME", "")
    if name == "pull_request_target":
        raise SystemExit("twinge action: local mode refuses to run on pull_request_target (untrusted code would meet repository secrets). Use mode: remote.")
    pr = event.get("pull_request")
    if pr is None:
        return
    head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
    base_repo = ((pr.get("base") or {}).get("repo") or {}).get("full_name")
    if head_repo and base_repo and head_repo != base_repo:
        raise SystemExit(f"twinge action: pull request comes from a fork ({head_repo}); local mode is disabled for forks because repository secrets are not (and must not be) available to them. Use mode: remote with a Twinge server.")


def main() -> int:
    mode = os.environ.get("TWINGE_MODE", "local").strip().lower()
    if mode not in ("local", "remote"):
        raise SystemExit(f"twinge action: unknown mode '{mode}' (expected local or remote)")
    event = _event()
    url = _pr_url(event)
    owner, repo, number = parse_pr_url(url)
    if mode == "remote":
        server = os.environ.get("TWINGE_SERVER", "").strip()
        if not server:
            raise SystemExit("twinge action: remote mode needs the 'server' input")
        report = request_remote_run(server, url, token=os.environ.get("TWINGE_REMOTE_TOKEN") or None)
    else:
        _refuse_unsafe_local(event)
        from twinge.engine import EngineOptions, run
        from twinge.github import prepare_pr

        target = prepare_pr(url)
        options = EngineOptions(
            mutants=int(os.environ.get("TWINGE_MUTANTS", "12")),
            max_suggested=int(os.environ.get("TWINGE_MAX_SUGGESTED", "6")),
            budget_usd=float(os.environ.get("TWINGE_BUDGET", "0.5")),
        )
        report = run(target, options)
        Path("twinge-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    review = render_review(report)
    Path("twinge-review.json").write_text(json.dumps(review, indent=2, ensure_ascii=False), encoding="utf-8")
    print(review["body"])
    if _truthy(os.environ.get("TWINGE_POST_REVIEW", "true")):
        token = os.environ.get("GITHUB_TOKEN") or None
        commit_id = (report.get("target") or {}).get("head_sha") or None
        try:
            created = post_review(owner, repo, number, review, token=token, commit_id=commit_id)
            print(f"posted review {created.get('html_url', '')}")
        except Exception as exc:  # noqa: BLE001
            print(f"twinge action: could not post the review: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
