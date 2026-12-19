"""Git helpers: materialise head/base trees and build the probe tree."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .diffparse import FileDiff


class GitError(RuntimeError):
    pass


class Repo:
    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()

    def git(self, *args: str, check: bool = True, binary: bool = False) -> str | bytes:
        proc = subprocess.run(
            ["git", "-C", str(self.path), *args],
            capture_output=True,
            timeout=300,
        )
        if check and proc.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace')[:500]}")
        if binary:
            return proc.stdout
        return proc.stdout.decode("utf-8", "replace")

    def resolve(self, ref: str) -> str:
        return self.git("rev-parse", ref).strip()

    def merge_base(self, base: str, head: str) -> str:
        return self.git("merge-base", base, head).strip()

    def diff(self, base: str, head: str) -> str:
        """Diff from the merge-base of base and head to head (what the PR changes)."""
        return self.git("diff", "--no-color", "--no-ext-diff", "-U0", f"{base}...{head}")

    def diff_full(self, base: str, head: str, context: int = 3) -> str:
        return self.git("diff", "--no-color", "--no-ext-diff", f"-U{context}", f"{base}...{head}")

    def show(self, ref: str, path: str) -> str | None:
        proc = subprocess.run(
            ["git", "-C", str(self.path), "show", f"{ref}:{path}"],
            capture_output=True,
            timeout=120,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.decode("utf-8", "replace")

    def worktree(self, ref: str, dest: str | Path) -> Path:
        dest = Path(dest).resolve()
        if dest.exists():
            self.remove_worktree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "--detach", "--force", str(dest), ref)
        return dest

    def remove_worktree(self, dest: str | Path) -> None:
        dest = Path(dest).resolve()
        subprocess.run(
            ["git", "-C", str(self.path), "worktree", "remove", "--force", str(dest)],
            capture_output=True,
            timeout=120,
        )
        subprocess.run(["git", "-C", str(self.path), "worktree", "prune"], capture_output=True, timeout=120)
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)


def _safe_target(root: Path, rel: str) -> Path | None:
    """Resolve ``rel`` inside ``root``; None if it escapes or crosses a symlink."""
    root = root.resolve()
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    # Refuse to write through symlinks anywhere along the relative path.
    probe = root
    for part in Path(rel).parts:
        probe = probe / part
        if probe.is_symlink():
            return None
    return candidate


def make_probe_tree(repo: Repo, head_tree: Path, base: str, files: list[FileDiff]) -> Path:
    """Turn a head worktree into the probe tree: base source files, head tests.

    Every changed non-test file is reverted to its base content (or removed if
    the PR added it). Changed test files keep their head content.
    """
    for fd in files:
        if fd.is_test:
            continue
        target = _safe_target(head_tree, fd.path)
        if target is None:
            continue
        if fd.is_deleted:
            # the PR deleted a source file: probe should still have the base one
            content = repo.show(base, fd.old_path)
            if content is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            continue
        if fd.is_new:
            if target.exists() and not target.is_symlink():
                target.unlink()
            continue
        content = repo.show(base, fd.old_path)
        if content is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    return head_tree
