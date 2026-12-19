export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";

export type VerdictLabel = "PROVEN" | "PARTIAL" | "UNPROVEN" | "COULD_NOT_RUN";

export interface RunSummary {
  verdict: VerdictLabel;
  score: number;
  reasons: string[];
  title: string;
  suggested: number;
  survivors: number;
  killed: number;
  valid: number;
  total_s: number | null;
  cost_usd: number;
  served_models: string[];
}

export interface RunItem {
  id: string;
  pr_url: string;
  owner: string;
  repo: string;
  number: number;
  status: "queued" | "running" | "done" | "error";
  error: string | null;
  created_at: string;
  finished_at: string | null;
  summary?: RunSummary;
}

export interface CallRecord {
  id: string;
  purpose: string;
  requested_model: string;
  served_model: string | null;
  latency_s: number;
  prompt_tokens: number;
  completion_tokens: number;
  reasoning_tokens: number;
  cost_usd: number;
  trace_id: string | null;
  status: string;
  error: string | null;
}

export interface TestVerdict {
  nodeid: string;
  file: string;
  delta_status: string;
  head_runs: string[];
  head: string;
  probe: string | null;
  probe_failure: string | null;
  probe_reason: string | null;
  distinguishes: boolean;
  kind: string;
}

export interface Mutant {
  id: string;
  file: string;
  line: number;
  original: string;
  replacement: string;
  bug_class: string;
  rationale: string;
  status: string;
  possibly_equivalent: boolean;
  killed_by: string[];
  survived: boolean | null;
  outcome: string;
  duration_s: number;
}

export interface SuggestedTest {
  id: string;
  file: string;
  insert_after_line: number;
  code: string;
  test_name: string;
  target_mutant: string;
  passes_head_runs: number;
  fails_target_mutant: boolean;
  fails_on_probe: boolean | null;
  repair_rounds: number;
  verified: boolean;
  suggestion_block: string;
}

export interface Report {
  schema: string;
  run_id: string;
  created_at: string;
  target: {
    kind: string;
    url: string;
    owner: string;
    repo: string;
    number: number | null;
    title: string;
    author: string;
    intent?: string;
    intent_reason?: string;
    head_sha?: string;
    base_sha?: string;
  };
  verdict: {
    label: VerdictLabel;
    score: number;
    raw_kill_rate: number;
    adjusted_kill_rate: number;
    distinguishing_tests: number;
    hollow_tests: number;
    new_api_tests: number;
    preserved_tests: number;
    broken_tests: number;
    flaky_tests: number;
    mutants_valid: number;
    mutants_killed: number;
    mutants_survived: number;
    suggested_tests: number;
    reasons: string[];
    notes: string[];
  };
  diff: { files: { path: string; is_test: boolean; is_source: boolean; is_new: boolean; is_deleted: boolean; added_lines: number }[] };
  step_a: { ran: boolean; note: string; duration_s: number; tests: TestVerdict[] };
  step_b: {
    ran: boolean;
    targets: string[];
    suite_duration_s: number;
    mutants_total: number;
    mutants_valid: number;
    mutants_invalid: number;
    killed: number;
    survived: number;
    possibly_equivalent: number;
    raw_kill_rate: number;
    adjusted_kill_rate: number;
    duration_s: number;
    workers: number;
    mutants: Mutant[];
  };
  step_c: { ran: boolean; verified: number; suggestions: SuggestedTest[] };
  routing: {
    session_id: string;
    summary: { calls: number; ok: number; cost_usd: number; latency_s: number; by_model: Record<string, { calls: number; cost_usd: number; completion_tokens: number; latency_s: number }> };
    calls: CallRecord[];
  };
  timing: Record<string, number>;
  budget: { spent_usd: number; cap_usd: number | null };
}

export interface RunDetail extends RunItem {
  report: Report | null;
}

export async function apiGet<T>(path: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, { cache: "no-store" });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      detail = j.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

export async function apiPost<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      detail = j.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

export function verdictTone(label?: string): string {
  switch (label) {
    case "PROVEN":
      return "tone-proven";
    case "PARTIAL":
      return "tone-partial";
    case "UNPROVEN":
      return "tone-unproven";
    default:
      return "tone-muted";
  }
}

export function shortSha(sha?: string): string {
  return sha ? sha.slice(0, 7) : "";
}
