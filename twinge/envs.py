"""Create Python environments for a repository and run pytest in them."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

_RESULT_RE = re.compile(r"^(PASSED|FAILED|ERROR|XFAIL|XPASS) (\S+?)(?: - (.*))?$")
_COLLECT_ERR_RE = re.compile(r"^ERROR collecting (\S+)")


@dataclass
class PytestRun:
    exit_code: int
    outcomes: dict[str, str] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    duration_s: float = 0.0
    timed_out: bool = False
    output_tail: str = ""
    collection_errors: list[str] = field(default_factory=list)
    output: str = ""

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


def tree_pythonpath(tree: str | Path) -> str:
    """PYTHONPATH for running tests in a source tree.

    The environment has a non-editable install of the base code in site-packages;
    the tree under test must win, including for src-layout projects (``src/``).
    """
    tree = Path(tree)
    return f"{tree}{os.pathsep}{tree / 'src'}"


def python_in(env_dir: str | Path) -> Path:
    env_dir = Path(env_dir)
    if os.name == "nt":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


_SECRET_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "API_KEY", "APIKEY", "PRIVATE_KEY", "ACCESS_KEY", "COOKIE", "COOKIE")
_KEEP_ENV = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "TERM", "VIRTUAL_ENV", "PATHEXT", "WINDIR", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMDATA", "NUMBER_OF_PROCESSORS", "OS", "SHELL")


def clean_env(extra: dict | None = None) -> dict:
    """Environment for subprocesses that run untrusted repository code.

    Only a small allowlist of variables is inherited; anything that looks like
    a credential (API keys, tokens, secrets) is dropped, then ``extra`` is
    applied.
    """
    env = {}
    for key in _KEEP_ENV:
        if key in os.environ:
            env[key] = os.environ[key]
    if os.name == "nt":
        for key, value in os.environ.items():
            upper = key.upper()
            if upper.startswith(("SYSTEM", "COMSPEC", "PATHEXT", "WINDIR")):
                env[key] = value
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONHASHSEED"] = "0"
    if extra:
        env.update(extra)
    return env


def _run(cmd: list[str], cwd: str | Path | None = None, timeout: int = 600, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, timeout=timeout, env=env if env is not None else clean_env())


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
        # Non-editable install: the environment is cached per repository and must not
        # point at a worktree that is deleted after the run. Each run puts its own
        # tree first on PYTHONPATH so the tree under test wins over this copy.
        proc = step([uv, "pip", "install", "-q", "--python", py, f"{repo_dir}{spec}"])
        if proc.returncode != 0:
            # retry without build isolation (older setuptools projects)
            proc = step([uv, "pip", "install", "-q", "--python", py, "--no-build-isolation", f"{repo_dir}{spec}"])
        if proc.returncode != 0:
            # retry without extras
            step([uv, "pip", "install", "-q", "--python", py, str(repo_dir)])
    for group in groups:
        step([uv, "pip", "install", "-q", "--python", py, "--group", group])
    for req in extra_requirement_files(repo_dir):
        step([uv, "pip", "install", "-q", "--python", py, "-r", str(req)])
    pkgs = ["pytest", "pytest-asyncio", "pytest-mock", *(extra_pip or [])]
    step([uv, "pip", "install", "-q", "--python", py, *pkgs])
    return {"ok": python_in(env_dir).exists(), "python": py, "log": "\n".join(log)[-3000:]}


def pytest_env(extra: dict | None = None, sandbox_home: str | Path | None = None) -> dict:
    """Minimal environment for pytest: no credentials from the parent process.

    When ``sandbox_home`` is given, HOME/USERPROFILE/APPDATA/TEMP point at a
    throwaway directory so code under test cannot read the real user profile.
    """
    env = clean_env(extra)
    if sandbox_home is not None:
        home = str(sandbox_home)
        for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
            env[key] = home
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
    sandbox_home = tempfile.mkdtemp(prefix="twinge-home-")
    try:
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, timeout=timeout, env=pytest_env(env, sandbox_home=sandbox_home))
            out = (proc.stdout + b"\n" + proc.stderr).decode("utf-8", "replace")
            code = proc.returncode
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            out = ((exc.stdout or b"") + b"\n" + (exc.stderr or b"")).decode("utf-8", "replace")
            code = -9
    finally:
        shutil.rmtree(sandbox_home, ignore_errors=True)
    duration = time.perf_counter() - t0
    outcomes: dict[str, str] = {}
    reasons: dict[str, str] = {}
    collection_errors: list[str] = []
    for line in out.splitlines():
        m = _RESULT_RE.match(line.strip())
        if m:
            status = {"PASSED": "passed", "FAILED": "failed", "ERROR": "error", "XFAIL": "skipped", "XPASS": "passed"}[m.group(1)]
            nodeid = m.group(2)
            if nodeid.endswith(".py") or "::" not in nodeid:
                if m.group(1) == "ERROR":
                    collection_errors.append(nodeid)
                    if m.group(3):
                        reasons.setdefault(nodeid, m.group(3))
                continue
            outcomes[nodeid] = status
            if m.group(3):
                reasons[nodeid] = m.group(3)
            continue
        mc = _COLLECT_ERR_RE.match(line.strip())
        if mc:
            collection_errors.append(mc.group(1))
    return PytestRun(
        exit_code=code,
        outcomes=outcomes,
        reasons=reasons,
        duration_s=round(duration, 2),
        timed_out=timed_out,
        output_tail=out[-4000:],
        collection_errors=collection_errors,
        output=out,
    )


def collection_error_text(run: PytestRun, file: str) -> str:
    """The ``E   ...`` lines pytest printed for a collection error in ``file``."""
    lines = run.output.splitlines()
    start = None
    for i, line in enumerate(lines):
        if "ERROR collecting" in line and file in line:
            start = i
            break
    if start is None:
        return ""
    picked: list[str] = []
    for line in lines[start + 1 : start + 60]:
        if line.startswith("===") or line.startswith("___"):
            break
        if line.startswith("E "):
            picked.append(line[1:].strip())
    return " | ".join(picked)[:500]
