"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { API_BASE, apiGet, apiPost } from "@/lib/api";

interface Allowlist {
  repos: string[];
  run_budget_usd: number;
}

const SAMPLES: { label: string; url: string; note: string }[] = [
  { label: "twinge-demo #1", url: "https://github.com/RaYYeR220/twinge-demo/pull/1", note: "demo mirror: a fix whose test is hollow" },
  { label: "twinge-demo #2", url: "https://github.com/RaYYeR220/twinge-demo/pull/2", note: "demo mirror: a fix with a real test" },
];

export default function TryPage() {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [allow, setAllow] = useState<Allowlist | null>(null);

  useEffect(() => {
    apiGet<Allowlist>("/api/allowlist")
      .then(setAllow)
      .catch(() => setAllow(null));
  }, []);

  async function submit(target?: string) {
    const pr = (target ?? url).trim();
    if (!pr) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiPost<{ id: string }>("/runs", { pr_url: pr });
      router.push(`/runs/${res.id}`);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <main className="container page">
      <div className="eyebrow">Live run</div>
      <h1 className="title" style={{ marginTop: 10 }}>
        Paste a pull request URL.
      </h1>
      <p className="muted" style={{ maxWidth: 640, marginTop: 14 }}>
        Twinge clones the PR, builds its test environment in a throwaway sandbox, and runs the three steps while you
        watch. No account, no token, nothing to install.
      </p>

      <form
        className="row"
        style={{ marginTop: 28, maxWidth: 760 }}
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <input
          className="input"
          placeholder="https://github.com/owner/repo/pull/123"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          aria-label="Pull request URL"
        />
        <button className="btn btn-primary" type="submit" disabled={busy || !url.trim()}>
          {busy ? "Starting…" : "Analyse"}
        </button>
      </form>
      {error && (
        <div className="card card-pad" style={{ marginTop: 16, maxWidth: 760, borderColor: "var(--unproven)", color: "var(--unproven)" }}>
          {error}
        </div>
      )}

      <div style={{ marginTop: 40 }}>
        <div className="eyebrow">Demo mirrors</div>
        <div className="grid-2" style={{ marginTop: 12, maxWidth: 980 }}>
          {SAMPLES.map((s) => (
            <button key={s.url} className="card card-pad" style={{ textAlign: "left", cursor: "pointer", color: "inherit", font: "inherit" }} onClick={() => submit(s.url)} disabled={busy}>
              <div className="mono" style={{ color: "var(--accent)" }}>
                {s.label}
              </div>
              <div style={{ fontSize: 17, marginTop: 6 }}>{s.note}</div>
              <div className="mono faint" style={{ marginTop: 8 }}>
                {s.url.replace("https://github.com/", "")}
              </div>
            </button>
          ))}
        </div>
      </div>

      <div style={{ marginTop: 40, maxWidth: 760 }}>
        <div className="eyebrow">Hosted demo allowlist</div>
        <p className="muted" style={{ marginTop: 8 }}>
          The hosted demo runs untrusted pull request code, so it only accepts repositories whose environments are
          pre-approved{allow ? ` (budget ${allow.run_budget_usd.toFixed(2)} USD per run)` : ""}. For any other repository,
          run <span className="mono">twinge pr &lt;url&gt;</span> locally or add the GitHub Action to your CI.
        </p>
        {allow && (
          <div className="row" style={{ flexWrap: "wrap", gap: 8, marginTop: 12 }}>
            {allow.repos.map((r) => (
              <span key={r} className="badge tone-muted">
                {r}
              </span>
            ))}
          </div>
        )}
        <div className="mono faint" style={{ marginTop: 14 }}>
          API: {API_BASE}
        </div>
      </div>
    </main>
  );
}
