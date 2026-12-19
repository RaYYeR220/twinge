"""Plant realistic bugs in a pull request's changed lines."""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, field
from typing import Any

from .llm import LLMClient, LLMResult
from .prompts import EQUIV_SYSTEM, EQUIV_USER, MUTANTS_HARD_USER, MUTANTS_SYSTEM, MUTANTS_USER


@dataclass
class Mutant:
    id: str
    file: str
    line: int
    original: str
    replacement: str
    bug_class: str = ""
    rationale: str = ""
    status: str = "pending"  # pending | applied | invalid | noop | parse_error
    possibly_equivalent: bool = False
    equivalent_reason: str | None = None
    killed_by: list[str] = field(default_factory=list)
    survived: bool | None = None
    outcome: str = ""  # killed | survived | skipped
    duration_s: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _ast_dump(src: str) -> str | None:
    try:
        return ast.dump(ast.parse(src))
    except SyntaxError:
        return None


def apply_mutant_to_text(text: str, mutant: Mutant) -> tuple[str | None, str]:
    """Return (new_text, status). Status is applied, invalid, noop or parse_error."""
    if "\n" in mutant.original or "\n" in mutant.replacement:
        return None, "invalid"
    if not mutant.original.strip():
        return None, "invalid"
    lines = text.splitlines()
    target = mutant.original.strip()
    idx: int | None = None
    if 1 <= mutant.line <= len(lines) and lines[mutant.line - 1].strip() == target:
        idx = mutant.line - 1
    if idx is None:
        for delta in range(1, 6):
            for cand in (mutant.line - 1 + delta, mutant.line - 1 - delta):
                if 0 <= cand < len(lines) and lines[cand].strip() == target:
                    idx = cand
                    break
            if idx is not None:
                break
    if idx is None:
        matches = [i for i, ln in enumerate(lines) if ln.strip() == target]
        if len(matches) == 1:
            idx = matches[0]
    if idx is None:
        return None, "invalid"

    orig_line = lines[idx]
    indent = orig_line[: len(orig_line) - len(orig_line.lstrip())]
    repl_body = mutant.replacement.strip()
    new_line = (indent + repl_body) if repl_body else ""
    new_lines = list(lines)
    new_lines[idx] = new_line
    trailing = "\n" if text.endswith("\n") else ""
    new_text = "\n".join(new_lines) + trailing
    if new_text == text:
        return None, "noop"
    before = _ast_dump(text)
    after = _ast_dump(new_text)
    if after is None:
        return None, "parse_error"
    if before == after:
        return None, "noop"
    return new_text, "applied"


def parse_mutants(payload: Any, source_files: set[str], limit: int) -> list[Mutant]:
    """Turn the model's JSON reply into validated Mutant objects (not yet applied)."""
    raw_list: list[Any] = []
    if isinstance(payload, dict):
        for key in ("mutants", "bugs", "items"):
            if isinstance(payload.get(key), list):
                raw_list = payload[key]
                break
    elif isinstance(payload, list):
        raw_list = payload
    out: list[Mutant] = []
    seen: set[tuple[str, int, str, str]] = set()
    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        file = str(raw.get("file") or "").strip().lstrip("./")
        original = raw.get("original")
        replacement = raw.get("replacement")
        if not file or not isinstance(original, str) or not isinstance(replacement, str):
            continue
        if file not in source_files:
            continue
        try:
            line = int(raw.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        key = (file, line, original.strip(), replacement.strip())
        if key in seen:
            continue
        seen.add(key)
        out.append(
            Mutant(
                id=f"m{len(out) + 1}",
                file=file,
                line=line,
                original=original.strip(),
                replacement=replacement.strip(),
                bug_class=str(raw.get("bug_class") or "")[:60],
                rationale=str(raw.get("rationale") or "")[:300],
            )
        )
        if len(out) >= limit:
            break
    return out


async def generate_mutants(llm: LLMClient, diff_text: str, source_files: set[str], n: int = 12, hard: bool = False, id_offset: int = 0) -> tuple[list[Mutant], LLMResult]:
    template = MUTANTS_HARD_USER if hard else MUTANTS_USER
    user = template.format(n=n, diff=diff_text[:24000])
    payload, result = await llm.complete_json(MUTANTS_SYSTEM, user, purpose="mutants_hard" if hard else "mutants", max_tokens=14000)
    if not result.ok:
        return [], result
    parsed = parse_mutants(payload, source_files, n)
    for i, m in enumerate(parsed):
        m.id = f"m{id_offset + i + 1}"
    return parsed, result


async def judge_equivalence(llm: LLMClient, mutants: list[Mutant]) -> LLMResult | None:
    """Ask the model to flag survivors that look semantically equivalent."""
    survivors = [m for m in mutants if m.survived]
    if not survivors:
        return None
    blocks = []
    for m in survivors:
        blocks.append(
            f"[{m.id}] file {m.file} line {m.line}\noriginal: {m.original}\nmutant:   {m.replacement}\nrationale: {m.rationale}"
        )
    payload, result = await llm.complete_json(EQUIV_SYSTEM, EQUIV_USER.format(mutants="\n\n".join(blocks)), purpose="equivalence", max_tokens=5000)
    if not result.ok or not isinstance(payload, dict):
        return result
    by_id = {m.id: m for m in mutants}
    for j in payload.get("judgments") or []:
        if not isinstance(j, dict):
            continue
        m = by_id.get(str(j.get("id")))
        if m is None:
            continue
        m.possibly_equivalent = str(j.get("equivalent", "no")).lower() in ("yes", "true", "maybe")
        m.equivalent_reason = str(j.get("reason") or "")[:200]
    return result
