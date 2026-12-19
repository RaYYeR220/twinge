"""Create Python environments for a repository and run pytest in them."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

_RESULT_RE = re.compile(r"^(PASSED|FAILED|ERROR|XFAIL|XPASS) (\S+?)(?: - .*)?$")
_COLLECT_ERR_RE = re.compile(r"^ERROR collecting (\S+)")


@dataclass
class PytestRun:
    exit_code: int
    outcomes: dict[str, str] = field(default_factory=dict)
    duration_s: float = 0.0
    timed_out: bool = False
    output_tail: str = ""
    collection_errors: list[str] = field(default_factory=list)

    def status_for(self, nodeid: str) -> str | None:
        """Outcome for a test node id; parametrised tests aggregate by prefix."""
        if nodeid in self.outcomes:
            return self.outcomes[nodeid]
        prefix = nodeid + "["
        statuses = {v for k, v in self.outcomes.items() if k.startswith(prefix)}
        if not statuses:
            return None
        if "failed" in statuses or "error" in statuses:
            return "failed"
        if "passed" in statuses:
            return "passed"
        return sorted(statuses)[0]

    @property
    def collected(self) -> bool:
        return not self.collection_errors


def python_in(env_dir: str | Path) -> Path:
    env_dir = Path(env_dir)
    if os.name == "nt":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


def _run(cmd: list[str], cwd: str | Path | None = None, timeout: int = 600, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, timeout=timeout, env=env)


def detect_test_extras(repo_dir: Path) -> list[str]:
    """Find test dependency groups declared by the project."""
    extras: list[str] = []
    pyproject = repo_dir / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8") if pyproject.exists() else ""
    for name in ("test", "tests", "testing", "dev", "develop"):
        if re.search(rf"^\s*{name}\s*=\s*\[", text, flags=re.M):
            extras.append(name)
            break
    for name in ("test", "tests", "dev"):
        if re.search(rf"\[dependency-groups\][^\[]*\b{name}\s*=\s*\[", text, flags=re.S):
            if name not in extras:
                extras.append(name)
            break
    return extras


def detect_dependency_groups(repo_dir: Path) -> list[str]:
    """PEP 735 dependency groups that look like test/dev groups."""
    pyproject = repo_dir / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8") if pyproject.exists() else ""
    m = re.search(r"\[dependency-groups\](.*?)(?:\n\[|\Z)", text, flags=re.S)
    if not m:
        return []
    block = m.group(1)
    for name in ("test", "tests", "dev"):
        if re.search(rf"^\s*{name}\s*=\s*\[", block, flags=re.M):
            return [name]
    return []


def extra_requirement_files(repo_dir: Path) -> list[Path]:
    out: list[Path] = []
    for pattern in ("requirements-test.txt", "requirements_test.txt", "test-requirements.txt", "requirements-dev.txt", "requirements/tests.txt", "requirements/test.txt", "requirements/dev.txt"):
        p = repo_dir / pattern
        if p.exists():
            out.append(p)
    return out


def create_env(repo_dir: str | Path, env_dir: str | Path, extra_pip: list[str] | None = None, python_version: str | None = None, timeout: int = 600) -> dict:
    """Create a virtualenv in ``env_dir`` and install the project with pytest.

    Returns a dict with ``ok``, ``python`` and ``log`` (tail of installer output).
    """
    repo_dir = Path(repo_dir).resolve()
    env_dir = Path(env_dir).resolve()
    env_dir.parent.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv") or "uv"
    log: list[str] = []

    def step(cmd: list[str]) -> subprocess.CompletedProcess:
        proc = _run(cmd, cwd=repo_dir, timeout=timeout)
        log.append(proc.stdout.decode("utf-8", "replace")[-1500:] + proc.stderr.decode("utf-8", "replace")[-1500:])
        return proc

    if not python_in(env_dir).exists():
        cmd = [uv, "venv", "-q", "--seed", str(env_dir)]
        if python_version:
            cmd[3:3] = ["--python", python_version]
        proc = step(cmd)
        if proc.returncode != 0:
            return {"ok": False, "python": str(python_in(env_dir)), "log": "\n".join(log)[-3000:]}

    py = str(python_in(env_dir))
    extras = detect_test_extras(repo_dir)
    groups = detect_dependency_groups(repo_dir)
    spec = ".".join(["", *extras]) if extras else "."
    if (repo_dir / "pyproject.toml").exists() or (repo_dir / "setup.py").exists():
        proc = step([uv, "pip", "install", "-q", "--python", py, "-e", f"{repo_dir}{spec}"])
        if proc.returncode != 0:
            # retry without build isolation (older setuptools projects)
            proc = step([uv, "pip", "install", "-q", "--python", py, "--no-build-isolation", "-e", f"{repo_dir}{spec}"])
        if proc.returncode != 0:
            # fall back to a non-editable install
            step([uv, "pip", "install", "-q", "--python", py, str(repo_dir)])
    for group in groups:
        step([uv, "pip", "install", "-q", "--python", py, "--group", group])
    for req in extra_requirement_files(repo_dir):
        step([uv, "pip", "install", "-q", "--python", py, "-r", str(req)])
    pkgs = ["pytest", "pytest-asyncio", "pytest-mock", *(extra_pip or [])]
    step([uv, "pip", "install", "-q", "--python", py, *pkgs])
    return {"ok": python_in(env_dir).exists(), "python": py, "log": "\n".join(log)[-3000:]}


def pytest_env(extra: dict | None = None) -> dict:
    env = os.environ.copy()
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.pop("PYTEST_CURRENT_TEST", None)
    if extra:
        env.update(extra)
    return env


def run_pytest(
    python: str | Path,
    cwd: str | Path,
    targets: list[str] | None = None,
    timeout: int = 120,
    extra_args: list[str] | None = None,
    env: dict | None = None,
) -> PytestRun:
    """Run pytest and return per-node outcomes.

    Neutralises repo ``addopts`` (coverage flags and the like) and the cache
    provider so the run depends only on the tests themselves.
    """
    cmd = [
        str(python),
        "-m",
        "pytest",
        "-q",
        "-rA",
        "--no-header",
        "--color=no",
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=",
        *(extra_args or []),
    ]
    if targets:
        cmd.extend(targets)
    t0 = time.perf_counter()
    timed_out = False
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, timeout=timeout, env=pytest_env(env))
        out = (proc.stdout + b"\n" + proc.stderr).decode("utf-8", "replace")
        code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        out = ((exc.stdout or b"") + b"\n" + (exc.stderr or b"")).decode("utf-8", "replace")
        code = -9
    duration = time.perf_counter() - t0
    outcomes: dict[str, str] = {}
    collection_errors: list[str] = []
    for line in out.splitlines():
        m = _RESULT_RE.match(line.strip())
        if m:
            status = {"PASSED": "passed", "FAILED": "failed", "ERROR": "error", "XFAIL": "skipped", "XPASS": "passed"}[m.group(1)]
            nodeid = m.group(2)
            if nodeid.endswith(".py") or "::" not in nodeid:
                if m.group(1) == "ERROR":
                    collection_errors.append(nodeid)
                continue
            outcomes[nodeid] = status
            continue
        mc = _COLLECT_ERR_RE.match(line.strip())
        if mc:
            collection_errors.append(mc.group(1))
    return PytestRun(
        exit_code=code,
        outcomes=outcomes,
        duration_s=round(duration, 2),
        timed_out=timed_out,
        output_tail=out[-4000:],
        collection_errors=collection_errors,
    )
