import Link from "next/link";
import HeroObject from "@/components/HeroObject";
import evalRaw from "@/public/eval.json";

interface ArmLike {
  catch_rate: number;
}
const evalData = evalRaw as unknown as { n?: number; arms?: { twinge?: ArmLike; naive?: ArmLike } };

function pct(x: number | undefined): string {
  if (x === undefined || x === null) return "—";
  return `${Math.round(x * 100)}%`;
}

export default function Home() {
  const tw = evalData.arms?.twinge;
  const nv = evalData.arms?.naive;
  const n = evalData.n || 0;
  return (
    <main>
      <section className="hero">
        <div className="container hero-inner">
          <div className="hero-copy">
            <div className="eyebrow">Pull request tests, run not read</div>
            <h1>
              A test that can&apos;t feel the bug
              <br />
              isn&apos;t a test.
            </h1>
            <p className="hero-sub">
              Twinge runs a pull request&apos;s new tests against the old code, plants realistic bugs in the changed
              lines, and suggests the missing tests only after they have been seen to pass on the PR and fail on a bug.
            </p>
            <div className="row hero-ctas">
              <Link className="btn btn-primary" href="/try">
                Run it on a live PR
              </Link>
              <Link className="btn" href="/eval">
                See the eval
              </Link>
            </div>
            <div className="hero-proof mono">
              {tw && nv ? (
                <>
                  {n} real merged bug-fix PRs · Twinge caught the real bug in {pct(tw.catch_rate)} · one prompt to the
                  same model: {pct(nv.catch_rate)}
                </>
              ) : (
                <>Open source · Python / pytest · model calls routed by Fireworks Nexus Auto</>
              )}
            </div>
          </div>
          <HeroObject />
        </div>
      </section>

      <section className="container section-block">
        <div className="grid-3">
          <div className="card card-pad">
            <div className="eyebrow">01 · The PR&apos;s own tests</div>
            <h3>Would they notice if the change were wrong?</h3>
            <p className="muted">
              Each new or modified test runs on the PR head and on the old code. A test that passes on both is hollow:
              it would be green with or without the change.
            </p>
          </div>
          <div className="card card-pad">
            <div className="eyebrow">02 · Planted bugs</div>
            <h3>What behaviour does nothing pin down?</h3>
            <p className="muted">
              Ultra-fast open models through Fireworks Nexus Auto plant realistic mistakes in the changed lines. Every
              bug the tests still pass on is a behaviour nobody is checking.
            </p>
          </div>
          <div className="card card-pad">
            <div className="eyebrow">03 · Missing tests</div>
            <h3>Verified by running, not by asking</h3>
            <p className="muted">
              Twinge writes the missing test and keeps it only if it passes on the PR three times and fails when the
              planted bug is applied. It arrives as a suggestion you can commit in one click.
            </p>
          </div>
        </div>
      </section>

      <section className="container section-block">
        <h2 className="section">Two sides of the same PR</h2>
        <div className="grid-2">
          <div className="card card-pad">
            <div className="eyebrow">For maintainers</div>
            <p>
              A GitHub Action reviews the PR with the verdict and committable suggestions; the hosted page ranks a
              repository&apos;s open PRs by how much their tests actually prove.
            </p>
            <div className="code">uses: RaYYeR220/twinge@main</div>
          </div>
          <div className="card card-pad">
            <div className="eyebrow">For the agent that wrote the PR</div>
            <p>
              An MCP server and a CLI let a coding agent check its own tests before opening the PR and add the missing
              ones itself.
            </p>
            <div className="code">twinge check --apply</div>
          </div>
        </div>
      </section>
    </main>
  );
}
