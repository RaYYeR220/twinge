"""Command line interface: twinge pr, twinge check, twinge queue, twinge show."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__
from .engine import EngineOptions, Target, run
from .github import prepare_pr, render_summary_md


def _print_event(event: dict) -> None:
    if event.get("type") == "log":
        print("  ·", event["message"], flush=True)
    elif event.get("type") == "stage" and event.get("status") == "done":
        extra = {k: v for k, v in event.items() if k not in ("type", "stage", "status")}
        print(f"[{event['stage']}] {json.dumps(extra, ensure_ascii=False)}", flush=True)


def _options_from_args(args: argparse.Namespace) -> EngineOptions:
    return EngineOptions(
        mutants=args.mutants,
        max_suggested=args.max_suggested,
        model=args.model,
        budget_usd=args.budget,
        ledger_path=args.ledger,
        env_cache=args.env_cache,
        write_tests=not args.no_tests,
        workers=args.workers,
        timeout_suite=args.timeout_suite,
        timeout_mutant=args.timeout_mutant,
        timeout_test=args.timeout_test,
        keep_workdir=args.keep_workdir,
    )


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", dest="json_out", default="", help="write the full report JSON to this path ('-' for stdout)")
    p.add_argument("--mutants", type=int, default=12, help="how many planted bugs to ask the model for (default 12)")
    p.add_argument("--max-suggested", type=int, default=6, help="max missing tests to write and verify (default 6)")
    p.add_argument("--model", default="auto", help="Fireworks model id (default 'auto' = Nexus Auto)")
    p.add_argument("--budget", type=float, default=None, help="spend cap in USD for this run")
    p.add_argument("--ledger", default=None, help="JSONL file that accumulates every LLM call cost")
    p.add_argument("--env-cache", default=None, help="directory for cached virtualenvs (default ~/.twinge/envs)")
    p.add_argument("--workers", type=int, default=4, help="parallel worker copies for planted-bug runs")
    p.add_argument("--timeout-suite", type=int, default=180)
    p.add_argument("--timeout-mutant", type=int, default=120)
    p.add_argument("--timeout-test", type=int, default=90)
    p.add_argument("--no-tests", action="store_true", help="skip writing missing tests (steps A and B only)")
    p.add_argument("--keep-workdir", action="store_true", help="keep worktrees and copies for inspection")
    p.add_argument("--quiet", action="store_true")


def cmd_pr(args: argparse.Namespace) -> int:
    target = prepare_pr(args.url, cache_root=args.repo_cache)
    return _run_and_report(target, args)


def _git_out(cwd: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True).stdout.strip()


def cmd_check(args: argparse.Namespace) -> int:
    repo = Path(args.path or ".").resolve()
    base = args.base
    if not base:
        for cand in ("origin/main", "origin/master", "main", "master"):
            if subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", cand], capture_output=True).returncode == 0:
                base = cand
                break
    if not base:
        print("twinge check: could not find a base branch; pass --base <ref>", file=sys.stderr)
        return 2
    head = args.head or "HEAD"
    title = _git_out(repo, "log", "-1", "--format=%s", head)
    target = Target(kind="local", repo_path=str(repo), base_ref=base, head_ref=head, title=title, body="")
    code = _run_and_report(target, args)
    return code


def _run_and_report(target: Target, args: argparse.Namespace) -> int:
    options = _options_from_args(args)
    report = run(target, options, on_event=None if args.quiet else _print_event)
    summary = render_summary_md(report)
    print(summary)
    if args.json_out == "-":
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"report written to {args.json_out}")
    if getattr(args, "apply", False) and target.kind == "local":
        _apply_suggestions(report, Path(target.repo_path))
    return 0


def _apply_suggestions(report: dict, repo: Path) -> None:
    """Append verified suggested tests to their anchor files in the working tree."""
    by_file: dict[str, list[str]] = {}
    for s in report.get("step_c", {}).get("suggestions", []):
        by_file.setdefault(s["file"], []).append(s["code"].rstrip("\n"))
    for rel, codes in by_file.items():
        path = repo / rel
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        addition = "\n\n\n" + "\n\n\n".join(codes) + "\n"
        path.write_text(existing.rstrip("\n") + addition, encoding="utf-8")
        print(f"applied {len(codes)} suggested test(s) to {rel}")


def cmd_show(args: argparse.Namespace) -> int:
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    print(render_summary_md(report))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="twinge", description="Prove a pull request's tests before you trust them.")
    p.add_argument("--version", action="version", version=f"twinge {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    pr = sub.add_parser("pr", help="analyse a GitHub pull request by URL")
    pr.add_argument("url")
    pr.add_argument("--repo-cache", default=None)
    _add_common(pr)
    pr.set_defaults(func=cmd_pr)

    chk = sub.add_parser("check", help="analyse the current branch against its base (author side)")
    chk.add_argument("path", nargs="?", default=".")
    chk.add_argument("--base", default=None)
    chk.add_argument("--head", default=None)
    chk.add_argument("--apply", action="store_true", help="append verified suggested tests to the working tree")
    _add_common(chk)
    chk.set_defaults(func=cmd_check)

    sh = sub.add_parser("show", help="print the summary of a saved report")
    sh.add_argument("report")
    sh.set_defaults(func=cmd_show)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
