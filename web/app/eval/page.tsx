import evalData from "@/public/eval.json";

type Arm = {
  n: number;
  caught_real_bug: number;
  catch_rate: number;
  kept_tests: number;
  kept_hollow: number;
  hollow_rate: number;
  heldout_killed: number;
  heldout_mutants: number;
  heldout_kill_rate: number;
  seconds_median: number;
  cost_usd_per_pr: number;
  verdicts?: Record<string, number>;
};
type WtArm = Arm & { verdicts?: Record<string, number> };

function pct(x?: number | null): string {
  if (x === undefined || x === null) return "—";
  return `${Math.round(x * 100)}%`;
}

export default function EvalPage() {
  const data = evalData as unknown as {
    generated_at?: string;
    n?: number;
    arms?: Record<string, Arm> & { twinge_with_tests?: WtArm };
    field?: { n?: number; hollow?: number; total?: number; rate?: number };
    notes?: string[];
  };
  const arms = data.arms || {};
  const order = ["naive", "twinge"].filter((k) => arms[k]);
  const wt = arms["twinge_with_tests"];
  const names: Record<string, string> = {
    naive: "Naive: one prompt, same model",
    twinge: "Twinge: planted bugs + verified tests",
  };
  return (
    <main className="container page">
      <div className="eyebrow">Evaluation</div>
      <h1 className="title" style={{ marginTop: 10 }}>
        {data.n ?? 0} real merged bug-fix pull requests.
      </h1>
      <p className="muted" style={{ maxWidth: 720, marginTop: 14 }}>
        Every item is a merged bug-fix PR whose own test fails on the old code and passes on the PR. The human test is
        removed before any arm runs. A generated test catches the real bug when it passes on the PR head and fails on the
        old code. Held-out mutants are rule-based operator mutants on the changed functions, generated without a language
        model.
      </p>

      {order.length > 0 && (
        <div className="card" style={{ marginTop: 28, overflowX: "auto" }}>
          <table className="data">
            <thead>
              <tr>
                <th>Arm</th>
                <th>PRs</th>
                <th>Real bug caught</th>
                <th>Kept tests that are hollow</th>
                <th>Held-out mutants killed</th>
                <th>Median time / PR</th>
                <th>Cost / PR</th>
              </tr>
            </thead>
            <tbody>
              {order.map((k) => {
                const a = arms[k];
                return (
                  <tr key={k}>
                    <td>
                      <div>{names[k] || k}</div>
                      {a.verdicts && (
                        <div className="mono faint" style={{ marginTop: 4 }}>
                          {Object.entries(a.verdicts)
                            .map(([v, c]) => `${v} ${c}`)
                            .join(" · ")}
                        </div>
                      )}
                    </td>
                    <td className="mono">{a.n}</td>
                    <td className="mono">
                      {a.caught_real_bug}/{a.n} · {pct(a.catch_rate)}
                    </td>
                    <td className="mono">
                      {a.kept_hollow}/{a.kept_tests} · {pct(a.hollow_rate)}
                    </td>
                    <td className="mono">
                      {a.heldout_killed}/{a.heldout_mutants} · {pct(a.heldout_kill_rate)}
                    </td>
                    <td className="mono">{a.seconds_median}s</td>
                    <td className="mono">${a.cost_usd_per_pr.toFixed(4)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {wt && (
        <section style={{ marginTop: 40 }}>
          <h2 className="section">Twinge on pull requests as opened (their own tests present)</h2>
          <div className="card card-pad" style={{ maxWidth: 860 }}>
            <div className="row" style={{ flexWrap: "wrap", gap: 18 }}>
              {Object.entries(wt.verdicts || {}).map(([v, c]) => (
                <div key={v} className="stat">
                  <div className="num">{c}</div>
                  <div className="lbl">{v}</div>
                </div>
              ))}
              <div className="stat">
                <div className="num">{wt.kept_tests}</div>
                <div className="lbl">verified suggestions</div>
              </div>
              <div className="stat">
                <div className="num">
                  {wt.heldout_killed}/{wt.heldout_mutants}
                </div>
                <div className="lbl">held-out mutants killed by suggestions</div>
              </div>
            </div>
            <p className="muted" style={{ marginTop: 14 }}>
              {wt.n} pull requests, median {wt.seconds_median} s and ${wt.cost_usd_per_pr.toFixed(4)} per pull request. A suggestion is written only when a planted bug survives the pull request&apos;s own tests; each one was run (passes on the PR 3×, fails with its bug applied).
            </p>
          </div>
        </section>
      )}

      {data.field && (
        <section style={{ marginTop: 40 }}>
          <h2 className="section">Field finding</h2>
          <div className="card card-pad" style={{ maxWidth: 760 }}>
            <div className="num" style={{ fontSize: 40, fontWeight: 500, letterSpacing: "-0.03em" }}>
              {pct(data.field.rate)}
            </div>
            <p className="muted" style={{ marginTop: 8 }}>
              of the tests added by {data.field.n} recent merged pull requests pass on the old code too: they would be
              green with or without the change (tests that only exercise a new API are counted separately and excluded).
            </p>
            <div className="mono faint" style={{ marginTop: 10 }}>
              {data.field.hollow} of {data.field.total} new or modified test functions.
            </div>
          </div>
        </section>
      )}

      {data.notes && data.notes.length > 0 && (
        <section style={{ marginTop: 36 }}>
          <h2 className="section">Limits</h2>
          <div className="stack">
            {data.notes.map((nt, i) => (
              <div key={i} className="muted" style={{ maxWidth: 760 }}>
                {nt}
              </div>
            ))}
          </div>
        </section>
      )}

      <div className="mono faint" style={{ marginTop: 36 }}>
        Generated {data.generated_at || "—"} from results/*.json by eval/render.py. Nothing on this page is typed by hand.
      </div>
    </main>
  );
}
