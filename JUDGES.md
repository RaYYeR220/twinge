# Review Twinge in five minutes

## 1. Try it live (no account, no install)

Open <https://twinge-yehor8.vercel.app/try> and pick one of the demo mirrors, or paste:

- `https://github.com/python-poetry/tomlkit/pull/726` — a real merged bug fix. Its own tests are strong: expect **PROVEN** with a high kill rate.
- `https://github.com/RaYYeR220/twinge-demo/pull/2` — a small fix whose tests are hollow: expect **PARTIAL** with verified missing tests.

The run streams its steps. When it finishes you see the verdict, each of the pull request's own tests with its outcome on the PR and on the old code, every planted bug with caught / survived, every suggested test with the mutant it kills, and the routing ledger (which model served each call, latency, tokens, cost).

The hosted demo runs each pull request in a throwaway Docker container on a small GCE VM. It only accepts allowlisted repositories and caps spend per run and per day.

## 2. See the GitHub Action on real code

<https://github.com/RaYYeR220/twinge-demo/pulls> — a repository that mirrors real merged pull requests (tomlkit) plus one small synthetic fix. The Twinge workflow runs in remote mode on every pull request and posts the verdict as a review with committable suggestion blocks. Open pull request #2 to see the review with six verified suggestions.

The demo repository's workflow never checks out pull request code; the review is posted by the Action job with its own token.

## 3. Read the numbers

- <https://twinge-yehor8.vercel.app/eval> — the evaluation page.
- `results/dataset.json` — the 84 pull requests (repository, number, title, head and base commits, the tests that qualify them).
- `results/*.summary.json` — per-arm aggregates written by `eval/run_eval.py`; `results/field.json` — the field finding.
- `eval/` — the scripts that produced them: `dataset.py` (selection by execution), `run_eval.py` (arms), `rules_mutants.py` (held-out mutants), `field.py`, `render.py`. Nothing on the page or in the README numbers block is typed by hand.

What the evaluation compares, in one paragraph: every pull request is a merged Python bug fix whose own test fails on the old code and passes on the PR. The naive arm is one prompt to the same model: "write pytest tests for this diff", keeping the tests that pass on the head. The Twinge arm is the product. A generated test catches the real bug when it passes on the PR head and fails on the old code with a behaviour failure (a missing new name does not count). Held-out mutants are rule-based operator mutants on the changed functions, generated without a language model.

## 4. Run it yourself

```bash
git clone https://github.com/RaYYeR220/twinge && cd twinge
pip install -e ".[dev,server]"
pytest -q                                   # unit tests + end-to-end pipeline on a fixture repo
export FIREWORKS_API_KEY=...                # any Fireworks API key
twinge pr https://github.com/python-poetry/tomlkit/pull/726 --json report.json
```

## 5. Check the claims

- `CLAIMS.md` — every public claim tagged by evidence tier, with the file or command that reproduces it, plus what is not claimed.
- `HONEST-LIMITS.md` — scope, verdict thresholds, evaluation weaknesses, sandbox boundary, AI-assistance disclosure.
- `twinge/verdict.py` — the verdict rules in one readable function.

## Where the Fireworks Nexus work is

- **Building the product**: the coding agent (Claude Code) ran through Fireworks Nexus Auto (`nexus claude`), and the builder's Nexus account shows the build-week usage.
- **Inside the product**: every model call goes to Fireworks with model `auto` through a Nexus key: planted bugs, test writing, repairs, equivalence checks, intent. The routing ledger in each report is the evidence; reports show open-weight models serving the calls (DeepSeek V4.1 Flash Ultra-fast, GLM 5.3), with a pinned `glm-latest` fallback when a routed call truncates.
- **Why speed matters here**: a maintainer is waiting on the verdict and a PR author's agent is waiting on the missing tests, so the work is fanned out in parallel calls: a 10-mutant run finishes in seconds on Ultra-fast models.
