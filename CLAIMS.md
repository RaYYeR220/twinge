# Claims ledger

Every public statement about Twinge, tagged by evidence tier.

- **REPRODUCIBLE** — produced by a script in this repository from data in it; rerun the script to get the same number.
- **VERIFIED-LIVE** — observed on the live hosted service or a live GitHub run; the link is the evidence.
- **MECHANISM** — a statement about what the code does; the file is the evidence.
- **NOT CLAIMED** — things we deliberately do not say.

| Claim | Tier | Evidence / how to reproduce |
|---|---|---|
| The evaluation uses 84 merged Python bug-fix pull requests, selected by running their own tests | REPRODUCIBLE | `results/dataset.json`, `eval/dataset.py` |
| Per-arm numbers (real bug caught, hollow kept tests, held-out mutants killed, median seconds, cost per PR) | REPRODUCIBLE | `results/*.summary.json`; `python eval/run_eval.py <arm> --dataset ...`; `python eval/render.py` |
| Field finding: share of tests added by recent merged pull requests that pass on the old code too | REPRODUCIBLE | `results/field.json`; `python eval/field.py ...` |
| A suggested test is kept only after passing on the PR 3× and failing with its mutant | MECHANISM | `twinge/step_c.py` (`_verify`, `write_missing_tests`) |
| Verdicts come from execution results only; equivalent-mutant labels do not change the raw kill rate | MECHANISM | `twinge/verdict.py` |
| Every model call is recorded (served model, latency, tokens, cost, trace id) and spend is capped | MECHANISM | `twinge/llm.py`; `report["routing"]` |
| The hosted demo runs each pull request in a fresh sandbox container and only for allowlisted repositories | VERIFIED-LIVE | <https://twinge-yehor8.vercel.app/try>; `twinge/server/app.py`, `docker/Dockerfile` |
| The GitHub Action posts a verdict review with suggestion blocks on the demo repository | VERIFIED-LIVE | <https://github.com/RaYYeR220/twinge-demo/pull/2> (review by github-actions) |
| The product's model calls are served by Fireworks Nexus Auto on open-weight models | VERIFIED-LIVE | routing ledger in any live run; `twinge/llm.py` |
| The product was built with Claude Code routed through Fireworks Nexus Auto | DISCLOSED | builder's Nexus usage screenshots; `HONEST-LIMITS.md` |

## NOT CLAIMED

- That Twinge replaces human review, or that a `PROVEN` verdict means the pull request is correct.
- That a suggested test is the best or most idiomatic test for the behaviour.
- That the evaluation is a random sample of open-source pull requests: it is merged Python fixes with a test that fails on the old code, which over-represents self-contained fixes.
- That the planted bugs cover every behaviour of a change, or that the kill rate is a complete mutation score.
- That the hosted demo is safe for arbitrary repositories: it is restricted to an allowlist, and pull request code still shares a container with the engine process that holds the model API key (see `HONEST-LIMITS.md`).
- That the hosted demo keeps running indefinitely after judging: it is funded from a personal plan with a daily cap.
