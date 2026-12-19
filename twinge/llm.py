"""Fireworks Nexus Auto client with a per-call ledger and a hard budget guard.

Every model call made by Twinge goes through :class:`LLMClient`. Each call is
recorded as a :class:`CallRecord` (served model, latency, tokens, cost, trace
id) so the report can show exactly which model answered each step and how
much it cost. The budget guard stops calls once the configured spend cap is
reached; it never lets a run silently spend past it.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://api.fireworks.ai/inference/v1"
DEFAULT_MODEL = "auto"


class BudgetExceeded(RuntimeError):
    """Raised when a call would exceed the configured spend cap."""


@dataclass
class CallRecord:
    id: str
    purpose: str
    requested_model: str
    served_model: str | None
    latency_s: float
    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    cost_usd: float
    trace_id: str | None
    status: str  # ok | error | budget_stopped
    error: str | None = None
    session_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LLMResult:
    text: str
    parsed: Any | None
    record: CallRecord
    error: str | None = None
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None


class Budget:
    """Spend cap in USD, optionally backed by an append-only JSONL ledger."""

    def __init__(self, cap_usd: float | None = None, ledger_path: str | os.PathLike | None = None):
        self.cap_usd = cap_usd
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self._spent = 0.0
        if self.ledger_path and self.ledger_path.exists():
            for line in self.ledger_path.read_text(encoding="utf-8").splitlines():
                try:
                    self._spent += float(json.loads(line).get("cost_usd") or 0.0)
                except (ValueError, TypeError):
                    continue

    @property
    def spent_usd(self) -> float:
        return self._spent

    @property
    def remaining_usd(self) -> float | None:
        if self.cap_usd is None:
            return None
        return max(0.0, self.cap_usd - self._spent)

    def exceeded(self) -> bool:
        return self.cap_usd is not None and self._spent >= self.cap_usd

    def add(self, record: CallRecord) -> None:
        self._spent += max(0.0, record.cost_usd or 0.0)
        if self.ledger_path:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record.as_dict()) + "\n")


def extract_json(text: str) -> Any | None:
    """Pull the first JSON object/array out of a model reply.

    Handles markdown fences and leading/trailing prose. Returns None when no
    valid JSON can be found.
    """
    if not text:
        return None
    candidates = [text.strip()]
    fenced = re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    candidates.extend(c.strip() for c in fenced)
    for cand in candidates:
        try:
            return json.loads(cand)
        except (ValueError, TypeError):
            pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except (ValueError, TypeError):
                continue
    return None


class LLMClient:
    """Async OpenAI-compatible client for Fireworks Nexus.

    ``model="auto"`` lets Nexus Auto pick a model per call; a concrete model
    id can be pinned instead (for ablations).
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        budget: Budget | None = None,
        concurrency: int = 8,
        timeout_s: float = 180.0,
        max_retries: int = 2,
        session_id: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        fallback_model: str | None = "glm-latest",
    ):
        self.api_key = api_key if api_key is not None else load_api_key()
        self.base_url = base_url.rstrip("/")
        self.model = model
        # When the routed model truncates or fails on a structured call, retry once on a
        # pinned open model (glm-latest). None disables the fallback (pinned ablations).
        self.fallback_model = fallback_model if model == "auto" else None
        self.budget = budget if budget is not None else Budget()
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.session_id = session_id or f"twinge-{uuid.uuid4().hex[:12]}"
        self._sem = asyncio.Semaphore(max(1, concurrency))
        self._transport = transport
        self.records: list[CallRecord] = []

    def _new_record(self, purpose: str, status: str, error: str | None = None) -> CallRecord:
        return CallRecord(
            id=uuid.uuid4().hex[:10],
            purpose=purpose,
            requested_model=self.model,
            served_model=None,
            latency_s=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            reasoning_tokens=0,
            cost_usd=0.0,
            trace_id=None,
            status=status,
            error=error,
            session_id=self.session_id,
        )

    def _finish(self, record: CallRecord) -> CallRecord:
        self.records.append(record)
        self.budget.add(record)
        return record

    async def complete(
        self,
        system: str,
        user: str,
        *,
        purpose: str,
        max_tokens: int = 4000,
        json_mode: bool = True,
    ) -> LLMResult:
        result = await self._call(self.model, system, user, purpose=purpose, max_tokens=max_tokens, json_mode=json_mode)
        if self.fallback_model and self.fallback_model != self.model:
            truncated = result.record.status == "ok" and (result.truncated or (json_mode and result.parsed is None))
            if truncated or result.record.status == "error":
                fb = await self._call(self.fallback_model, system, user, purpose=f"{purpose}+fallback", max_tokens=max_tokens, json_mode=json_mode)
                if fb.record.status == "ok" and (not json_mode or fb.parsed is not None):
                    return fb
        return result

    async def _call(
        self,
        model: str,
        system: str,
        user: str,
        *,
        purpose: str,
        max_tokens: int,
        json_mode: bool,
    ) -> LLMResult:
        if self.budget.exceeded():
            rec = self._finish(self._new_record(purpose, "budget_stopped", "spend cap reached"))
            return LLMResult("", None, rec, "budget_stopped")

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        payload: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "x-fireworks-session-id": self.session_id,
        }
        url = f"{self.base_url}/chat/completions"

        last_error: str | None = None
        async with self._sem:
            client_kwargs: dict[str, Any] = {"timeout": self.timeout_s}
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                for attempt in range(self.max_retries + 1):
                    if self.budget.exceeded():
                        rec = self._finish(self._new_record(purpose, "budget_stopped", "spend cap reached"))
                        return LLMResult("", None, rec, "budget_stopped")
                    t0 = time.perf_counter()
                    try:
                        resp = await client.post(url, json=payload, headers=headers)
                    except httpx.HTTPError as exc:
                        last_error = f"{type(exc).__name__}: {exc}"
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
                    latency = time.perf_counter() - t0
                    if resp.status_code == 200:
                        data = resp.json()
                        choice = (data.get("choices") or [{}])[0]
                        message = choice.get("message") or {}
                        text = message.get("content") or ""
                        finish_reason = choice.get("finish_reason")
                        usage = data.get("usage") or {}
                        details = usage.get("completion_tokens_details") or {}
                        rec = CallRecord(
                            id=uuid.uuid4().hex[:10],
                            purpose=purpose,
                            requested_model=model,
                            served_model=resp.headers.get("x-firerouter-served-model") or data.get("model"),
                            latency_s=round(latency, 3),
                            prompt_tokens=int(usage.get("prompt_tokens") or 0),
                            completion_tokens=int(usage.get("completion_tokens") or 0),
                            reasoning_tokens=int(details.get("reasoning_tokens") or 0),
                            cost_usd=float(usage.get("cost") or 0.0),
                            trace_id=resp.headers.get("x-firerouter-trace-id"),
                            status="ok",
                            session_id=self.session_id,
                        )
                        self._finish(rec)
                        return LLMResult(text, extract_json(text) if json_mode else None, rec, None, truncated=(finish_reason == "length"))

                    body = resp.text[:400]
                    last_error = f"HTTP {resp.status_code}: {body}"
                    if resp.status_code == 400 and json_mode and "response_format" in body:
                        payload.pop("response_format", None)
                        continue
                    if resp.status_code in (429, 500, 502, 503, 504):
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
                    break

        rec = self._finish(self._new_record(purpose, "error", last_error))
        return LLMResult("", None, rec, last_error or "unknown error")

    async def complete_json(
        self, system: str, user: str, *, purpose: str, max_tokens: int = 4000
    ) -> tuple[Any | None, LLMResult]:
        result = await self.complete(system, user, purpose=purpose, max_tokens=max_tokens, json_mode=True)
        return result.parsed, result


def load_api_key() -> str:
    """Resolve the Fireworks API key from the environment or a local .env file."""
    key = os.environ.get("FIREWORKS_API_KEY")
    if key:
        return key.strip()
    # Only a user-owned config file, never a .env from the current directory:
    # Twinge runs inside repositories it does not own.
    candidates = [Path.home() / ".twinge" / ".env"]
    if os.environ.get("TWINGE_ENV_FILE"):
        candidates.insert(0, Path(os.environ["TWINGE_ENV_FILE"]))
    for candidate in candidates:
        if candidate.exists():
            for line in candidate.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("FIREWORKS_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(
        "FIREWORKS_API_KEY is not set. Export it or put FIREWORKS_API_KEY=... in a .env file."
    )


def ledger_summary(records: list[CallRecord]) -> dict[str, Any]:
    """Aggregate a list of call records for reports."""
    by_model: dict[str, dict[str, float]] = {}
    total_cost = 0.0
    total_latency = 0.0
    ok = 0
    for r in records:
        total_cost += r.cost_usd or 0.0
        total_latency += r.latency_s or 0.0
        if r.status == "ok":
            ok += 1
        name = r.served_model or r.requested_model or "unknown"
        bucket = by_model.setdefault(
            name, {"calls": 0, "cost_usd": 0.0, "completion_tokens": 0, "latency_s": 0.0}
        )
        bucket["calls"] += 1
        bucket["cost_usd"] += r.cost_usd or 0.0
        bucket["completion_tokens"] += r.completion_tokens or 0
        bucket["latency_s"] += r.latency_s or 0.0
    for bucket in by_model.values():
        bucket["cost_usd"] = round(bucket["cost_usd"], 6)
        bucket["latency_s"] = round(bucket["latency_s"], 2)
    return {
        "calls": len(records),
        "ok": ok,
        "cost_usd": round(total_cost, 6),
        "latency_s": round(total_latency, 2),
        "by_model": by_model,
    }
