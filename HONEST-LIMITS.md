# Honest limits

What Twinge does not do, what it gets wrong, and where the evaluation is weaker than we would like.

## Scope

- **Python and pytest only.** JavaScript/TypeScript, Go, Rust and other runners are not supported.
- **The hosted demo runs an allowlist of repositories** whose environments we have checked (`twinge/server/allowlist.json`). It refuses any other URL. Run Twinge locally or in your own CI for other repositories.
- **No fixing of the code under review.** Twinge judges tests; it does not rewrite the pull request.
- **Dependencies added by a pull request are not installed.** Environments are built from the base commit (so no build hook from a pull request runs during install). A pull request that adds a new dependency will usually show up as failing on its own head; Twinge reports that rather than guessing.
- **Test files that cannot be collected** (missing optional services, git submodules, unavailable data) are left out of the selected test targets; if every test is affected the verdict is `COULD NOT RUN`, never `UNPROVEN`.

## The verdict

- `PROVEN` needs both a test that fails on the old code with a behaviour failure and a kill rate of at least 80% of the planted bugs that were valid. `PARTIAL` is one of the two; `UNPROVEN` is neither. Thresholds are fixed constants (`twinge/verdict.py`), not tuned on the evaluation set.
- A test that fails on the old code only because a new name is missing (ImportError, missing attribute, unexpected keyword) is labelled `new_api` and does not count as proof. So is a test that passes on both versions (`hollow`), except for pull requests classified as refactors, where passing on both is expected (`preserved`).
- Intent (fix / feature / refactor / …) is classified by the model from the title, body and diff. A misclassified refactor flips how hollow tests are read.
- Equivalent mutants are judged by the model. They are labelled but **stay in the raw kill rate** that drives the verdict, so a model opinion cannot lift a pull request to `PROVEN`.

## The planted bugs

- The model proposes at most 12 single-line mutants on the added or modified lines. Lines the model finds boring get no mutants, so the kill rate describes the mutants that were proposed, not every behaviour of the change.
- If the model returns fewer mutants than asked, or none at all, the report says so; with no valid mutants the verdict falls back to step A alone (`PARTIAL` at best).
- A mutant that does not apply, does not parse, or leaves the syntax tree unchanged is rejected and counted as invalid before any test runs.

## The suggested tests

- A suggested test is kept only after it passed on the pull request three times in a row and failed with its target mutant applied. That is evidence it pins a behaviour; it is not a guarantee the test is idiomatic or matches the project's conventions.
- Suggested tests are appended to one existing test file as GitHub suggestion blocks. They are not committed by Twinge.
- At most 6 suggestions per pull request, at most 2 repair rounds each.
- A suggested test that also fails on the old code is marked as such; one that passes on the old code pins behaviour in the changed lines that the pull request did not change.

## The evaluation

- 84 pull requests from 6 public repositories. It is not a random sample of open source: it is merged Python pull requests whose own test fails on the old code and passes on the new one (selected by running them). This over-represents testable, self-contained fixes.
- The oracle is the real bug: a generated test catches it when it passes on the pull request head and fails on the old code with a behaviour failure (a missing new name does not count). That measures whether the generated test would have caught this change, not whether it is a good test.
- Held-out mutants are rule-based operator mutants on the changed functions, generated without a language model, limited to 8 per pull request. Many pull requests have zero eligible operators, so the held-out denominator is small.
- Both arms use the same model setting (Fireworks Nexus Auto). When a routed call truncates or fails on a structured reply, the client retries once on a pinned open model (`glm-latest`); the routing ledger in every report shows which model served each call.
- The naive arm gets one prompt with the source diff, up to 5 tests, and keeps the ones that pass on the head. The Twinge arm writes at most 6 tests per pull request. The comparison is of the kept tests each arm produced, per pull request.
- In the missing-test task the Twinge arm runs on the pull request with its test changes reverted (head source, base tests). When the base tests already catch every planted bug, Twinge suggests nothing for that pull request, while the naive arm still writes up to five tests; that is why the naive arm catches the real bug on some pull requests where Twinge proposes nothing.
- A field measurement of how often tests added by recent merged pull requests pass on the old code too was run (`eval/field.py`) and **not reported**: on a 60-PR sample, 210 of 340 test functions could not be evaluated reliably (their head run was not verified), so the share would have been computed on a biased subset. The script stays in the repository for anyone who wants to fix and rerun it.
- The naive arm occasionally returns no parseable tests in one shot (counted as errors and excluded from its n); Twinge's structured calls fall back to a pinned model, so its runs have no such errors.
- A verdict check (real pull request vs a hollowed twin with the checks removed from its new tests) was run twice (`eval/verdict_eval.py`) and is **not reported**, because both versions were flawed in opposite directions: when the twin kept `pytest.raises` blocks and calls that raise on the old code, Twinge rightly saw that those tests still fail without the change (30/30 real pinned, 14/30 twins pinned) while a one-prompt LLM judge guessed "not proven" more often; when the twin was made completely hollow (checks removed, calls kept, exceptions swallowed), both Twinge and the judge scored 30/30. The script stays in the repository; a better test would use hollow tests written by the model rather than mechanically hollowed ones.

## Security of the hosted demo

- Each hosted run executes in a fresh throwaway Docker container (non-root, dropped capabilities, CPU / memory / PID limits, read-only shared cache, its own output directory only). Pull request code runs in the same container as the engine process that holds the model API key; the pytest subprocesses Twinge spawns get an allowlisted environment without credentials, but the container itself has network access because the engine calls the model API and clones the repository.
- The service only accepts allowlisted repositories, caps each run at 0.20 USD, caps daily spend at 5 USD and rate-limits per address.
- The GitHub Action's local mode refuses to run on `pull_request_target` or on pull requests from forks, and checks the pull request against the GitHub API before running. The demo repository uses remote mode: the workflow never checks out pull request code, the server never receives a GitHub token, and the review is posted by the Action job itself.

## AI assistance

The rules of the Fireworks Ultra-fast Buildathon ask builders to disclose material AI assistance. Twinge was built with Claude Code as the coding agent, routed through Fireworks Nexus Auto (the coding sessions ran on the builder's Claude subscription for harder turns and Fireworks open-weight models for the rest). The product's own model calls run on Fireworks Nexus Auto. All evaluation numbers come from the scripts in `eval/`; nothing is typed by hand.
