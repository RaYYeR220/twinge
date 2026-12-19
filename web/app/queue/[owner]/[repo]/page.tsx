"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { RunItem, apiGet, verdictTone } from "@/lib/api";

export default function QueuePage() {
  const params = useParams<{ owner: string; repo: string }>();
  const router = useRouter();
  const owner = params?.owner || "";
  const repo = params?.repo || "";
  const [items, setItems] = useState<RunItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [target, setTarget] = useState("");

  const load = useCallback(async () => {
    if (!owner || !repo) return;
    try {
      const res = await apiGet<{ items: RunItem[] }>(`/queue/${owner}/${repo}`);
      setItems(res.items);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [owner, repo]);

  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load]);

  return (
    <main className="container page">
      <div className="eyebrow">Maintainer queue</div>
      <h1 className="title" style={{ marginTop: 10 }}>
        {owner}/{repo}
      </h1>
      <p className="muted" style={{ maxWidth: 640, marginTop: 14 }}>
        Pull requests of this repository that Twinge has analysed, ranked by how much their tests prove: proven changes
        first, then partial, then unproven. The maintainer reads the top of this list.
      </p>

      <form
        className="row"
        style={{ marginTop: 24, maxWidth: 520 }}
        onSubmit={(e) => {
          e.preventDefault();
          const [o, r] = target.trim().split("/");
          if (o && r) router.push(`/queue/${o}/${r}`);
        }}
      >
        <input className="input" placeholder="owner/repo" value={target} onChange={(e) => setTarget(e.target.value)} />
        <button className="btn" type="submit">
          Open
        </button>
      </form>

      {error && <div className="card card-pad" style={{ marginTop: 20, color: "var(--unproven)" }}>{error}</div>}

      {items && items.length === 0 && (
        <div className="card card-pad muted" style={{ marginTop: 28 }}>
          No runs for {owner}/{repo} yet. Open <Link href="/try" style={{ textDecoration: "underline" }}>Try a PR</Link> to start one.
        </div>
      )}

      {items && items.length > 0 && (
        <div className="card" style={{ marginTop: 28, overflowX: "auto" }}>
          <table className="data">
            <thead>
              <tr>
                <th>Verdict</th>
                <th>Pull request</th>
                <th>Evidence</th>
                <th>Suggested tests</th>
                <th>Run</th>
              </tr>
            </thead>
            <tbody>
              {items.map((it) => (
                <tr key={it.id}>
                  <td>
                    {it.summary ? <span className={`badge ${verdictTone(it.summary.verdict)}`}>{it.summary.verdict.replace("_", " ")}</span> : <span className="badge tone-muted">{it.status}</span>}
                  </td>
                  <td>
                    <Link href={`/runs/${it.id}`} style={{ textDecoration: "underline" }}>
                      #{it.number} {it.summary?.title || it.pr_url}
                    </Link>
                  </td>
                  <td className="mono">
                    {it.summary ? `${it.summary.killed}/${it.summary.valid} bugs · ${Math.round((it.summary.score || 0) * 100)}%` : "—"}
                  </td>
                  <td className="mono">{it.summary ? it.summary.suggested : "—"}</td>
                  <td className="mono faint">{it.summary?.total_s ? `${it.summary.total_s.toFixed(0)}s` : it.created_at.slice(0, 16).replace("T", " ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}
