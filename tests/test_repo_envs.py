import subprocess
from pathlib import Path

from twinge.diffparse import parse_unified_diff
from twinge.envs import create_env, run_pytest
from twinge.repo import Repo, make_probe_tree

BASE_CALC = '''def add(a, b):
    return a + b


def discount(price, pct):
    return price * (1 - pct / 100)
'''

HEAD_CALC = '''def add(a, b):
    return a + b


def clamp(value, lo, hi):
    return max(lo, min(value, hi))


def discount(price, pct):
    pct = clamp(pct, 0, 100)
    return price * (1 - pct / 100)
'''

BASE_TEST = '''from calc.calc import add, discount


def test_add():
    assert add(2, 3) == 5


def test_discount():
    assert discount(100, 10) == 90
'''

HEAD_TEST = BASE_TEST + '''

def test_discount_over_100_is_free():
    assert discount(100, 150) == 0


def test_clamp_returns_number():
    from calc.calc import clamp
    assert isinstance(clamp(5, 0, 10), int)
'''


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def make_repo(tmp_path: Path) -> tuple[Repo, str, str]:
    repo = tmp_path / "repo"
    (repo / "calc").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n\n'
        '[project]\nname = "calc"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["calc"]\n',
        encoding="utf-8",
    )
    (repo / "calc" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "calc" / "calc.py").write_text(BASE_CALC, encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(BASE_TEST, encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "-b", "pr")
    (repo / "calc" / "calc.py").write_text(HEAD_CALC, encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(HEAD_TEST, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "clamp discount percentage")
    head = _git(repo, "rev-parse", "HEAD").strip()
    return Repo(repo), base, head


def test_diff_parses_and_probe_tree_has_base_source_head_tests(tmp_path):
    repo, base, head = make_repo(tmp_path)
    diff = repo.diff(base, head)
    files = parse_unified_diff(diff)
    assert {f.path for f in files} == {"calc/calc.py", "tests/test_calc.py"}
    head_tree = repo.worktree(head, tmp_path / "wt_head")
    assert "clamp" in (head_tree / "calc" / "calc.py").read_text(encoding="utf-8")
    make_probe_tree(repo, head_tree, base, files)
    probe_src = (head_tree / "calc" / "calc.py").read_text(encoding="utf-8")
    probe_test = (head_tree / "tests" / "test_calc.py").read_text(encoding="utf-8")
    assert "clamp" not in probe_src
    assert "test_discount_over_100_is_free" in probe_test


def test_create_env_and_run_pytest_reports_outcomes(tmp_path):
    repo, base, head = make_repo(tmp_path)
    head_tree = repo.worktree(head, tmp_path / "wt_head")
    env = create_env(head_tree, tmp_path / "env")
    assert env["ok"], env["log"]
    run = run_pytest(env["python"], head_tree, timeout=120)
    assert run.exit_code == 0, run.output_tail
    assert run.status_for("tests/test_calc.py::test_add") == "passed"
    assert run.status_for("tests/test_calc.py::test_discount_over_100_is_free") == "passed"
    assert run.collected


def test_failing_test_is_reported_failed(tmp_path):
    repo, base, head = make_repo(tmp_path)
    head_tree = repo.worktree(head, tmp_path / "wt_head")
    env = create_env(head_tree, tmp_path / "env")
    (head_tree / "tests" / "test_calc.py").write_text(
        "def test_bad():\n    assert 1 == 2\n\ndef test_good():\n    assert True\n", encoding="utf-8"
    )
    run = run_pytest(env["python"], head_tree, targets=["tests/test_calc.py"], timeout=60)
    assert run.exit_code == 1
    assert run.status_for("tests/test_calc.py::test_bad") == "failed"
    assert run.status_for("tests/test_calc.py::test_good") == "passed"


def test_timeout_is_reported(tmp_path):
    repo, base, head = make_repo(tmp_path)
    head_tree = repo.worktree(head, tmp_path / "wt_head")
    env = create_env(head_tree, tmp_path / "env")
    (head_tree / "tests" / "test_slow.py").write_text(
        "import time\n\ndef test_slow():\n    time.sleep(5)\n", encoding="utf-8"
    )
    run = run_pytest(env["python"], head_tree, targets=["tests/test_slow.py"], timeout=1)
    assert run.timed_out
