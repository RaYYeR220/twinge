# Twinge

**A test that can't feel the bug isn't a test.**

Twinge checks a pull request's tests by running them. It runs the pull request's new tests against the old code, plants realistic bugs in the changed lines, and suggests a missing test only after that test has been seen to pass on the pull request and fail on a bug.

Maintainers get a verdict per pull request and committable suggestions. The agent that wrote the pull request can run the same check on itself before opening it.

```
$ twinge pr https://github.com/python-poetry/tomlkit/pull/726
Verdict: PROVEN (kill rate 100%)
  - 3 of 5 new or modified tests fail on the old code (they pin the change)
  - 2 of 5 tests pass on the old code too: hollow for a fix
  - 10 of 10 planted bugs in the changed lines were caught by the tests (100%)
  routing: 2 calls, $0.0066, models deepseek-v4p1-flash-1214-ultrafast
```

## Why

More than 40% of pull requests on GitHub now start as an agent's draft (Octoverse 2026), and most of them arrive "with tests". Reviewers cannot tell which tests prove anything. As the lld maintainer MaskRay wrote in December 2026: *"the new test often passes with or without the fix."*

Twinge answers that with execution, not opinion.

## How it works

```
pull request ──► fetch diff, build the test environment (base commit only, cached, copied per run)
   │
   ├─ Step A  the PR's own new tests
   │          run on the PR head (3×) and on the OLD code (base source + head tests)
   │          fails on old code with a behaviour failure → pins the change
   │          passes on both → hollow (for a fix or feature)
   │          fails only with Import/Attribute/TypeError → new API only, proves nothing
   │
   ├─ Step B  plant bugs in the changed lines
   │          Fireworks Nexus Auto proposes up to 12 realistic single-line mutants
   │          each valid mutant is applied and the tests run against it
   │          a mutant no test fails on → SURVIVED: behaviour nothing pins down
   │
   ├─ Step C  write the missing tests
   │          for each survivor: a test kept only if it passes on the PR 3× in a row
   │          and fails with that mutant applied (at most 2 repair rounds)
   │          when NO test in the PR distinguishes the change (hollow or absent
   │          tests): up to 3 change-pinning tests, kept only if they pass on the PR
   │          3× and fail on the old code with a behaviour failure
   │          everything is delivered as GitHub suggestion blocks
   │
   └─ Verdict  PROVEN / PARTIAL / UNPROVEN / COULD NOT RUN + kill rate + routing ledger
```

Every model call is recorded in a routing ledger: the model that served it, latency, tokens, cost and trace id. Verdicts come only from execution results; no model opinion enters the score.

## Evaluation

<!-- NUMBERS:START -->
Run `python eval/render.py` after the evaluation to render the numbers here from `results/*.json`.
<!-- NUMBERS:END -->

Reproduce: `results/dataset.json` lists the pull requests. `eval/dataset.py` selects them by execution, `eval/run_eval.py` runs each arm, `eval/field.py` measures the field finding, `eval/render.py` writes this section and `web/public/eval.json`.

## Install

```bash
pip install "git+https://github.com/RaYYeR220/twinge"
export FIREWORKS_API_KEY=...   # Fireworks API key; the model is "auto" (Nexus Auto) by default
```

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/) on PATH (used to build per-repository test environments).

## Use it

### Maintainer: check a pull request

```bash
twinge pr https://github.com/owner/repo/pull/123 --json report.json
```

`--mutants 12 --max-suggested 6 --budget 0.5 --model auto` are the defaults. `--model` accepts any Fireworks model id; pinning a model disables the fallback.

### Maintainer: GitHub Action

`.github/workflows/twinge.yml`:

```yaml
name: Twinge
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  twinge:
    runs-on: ubuntu-latest
    steps:
      - uses: RaYYeR220/twinge@main
        with:
          mode: local
          fireworks-api-key: ${{ secrets.FIREWORKS_API_KEY }}
```

Local mode runs only on `pull_request` events from the same repository; it refuses `pull_request_target` and fork pull requests, because untrusted code must never meet repository secrets. For fork pull requests use `mode: remote` with a Twinge server (`server: https://...`): the workflow never checks out pull request code, the server runs it in a sandbox, and the Action job posts the review with its own token. See [twinge-demo](https://github.com/RaYYeR220/twinge-demo) for a live example.

### Author: check before opening the pull request

```bash
twinge check --apply        # current branch vs its base; appends verified missing tests to the tree
```

### Coding agents: MCP server

```json
{
  "mcpServers": {
    "twinge": { "command": "twinge-mcp" }
  }
}
```

Tools: `check_tests` (run on the current branch), `get_report`, `apply_suggested_tests`.

### Hosted demo

<https://twinge-yehor8.vercel.app> — paste an allowlisted pull request URL, watch the steps stream, read the verdict, the survivors, the verified suggestions and the routing ledger. Queue view: `/queue/owner/repo` ranks pull requests by evidence.

## Repository layout

| Path | What |
|---|---|
| `twinge/engine.py` | pipeline: fetch → env → step A → step B → step C → verdict → report |
| `twinge/step_a.py`, `step_b.py`, `step_c.py` | the three steps (step C writes mutant-killing tests and change-pinning tests, each verified by running) |
| `twinge/mutants.py`, `verdict.py`, `prompts.py` | planted bugs, verdict rules, prompts |
| `twinge/llm.py` | Fireworks Nexus Auto client, routing ledger, budget guard, fallback on truncation |
| `twinge/envs.py`, `repo.py`, `diffparse.py`, `tests_ast.py` | environments, git trees, diffs, test discovery |
| `twinge/github.py`, `action.yml`, `action/entrypoint.py` | pull request metadata, review rendering, GitHub Action |
| `twinge/mcp_server.py`, `twinge/cli.py` | MCP server and CLI |
| `twinge/server/` | hosted FastAPI service (SQLite, SSE progress, allowlist, budget, rate limit, Docker runner) |
| `docker/Dockerfile` | sandbox image for one hosted run |
| `eval/` | dataset builder, evaluation arms, held-out mutants, field finding, renderer |
| `web/` | Next.js app (landing, try, run report, queue, eval) |
| `results/` | dataset list and evaluation outputs |

## Tests

```bash
pip install -e ".[dev,server]"
pytest -q
```

Unit tests cover the diff parser, AST test discovery, the mutant applier, probe-failure classification, verdict rules, the LLM client (mock transport: ledger, budget, retries, fallback), the MCP server, the review renderer and the hosted API. An end-to-end test runs the whole pipeline on a fixture repository with a fake model server.

## Limits

See [HONEST-LIMITS.md](HONEST-LIMITS.md): scope, verdict thresholds, what the planted bugs and the evaluation do and do not show, and the sandbox boundary of the hosted demo. A five-minute review path is in [JUDGES.md](JUDGES.md); every public claim is tagged in [CLAIMS.md](CLAIMS.md).

## Built with AI assistance

Twinge was built with Claude Code as the coding agent, routed through Fireworks Nexus Auto. The product's own model calls run on Fireworks Nexus Auto. See [HONEST-LIMITS.md](HONEST-LIMITS.md#ai-assistance).

## License

MIT
