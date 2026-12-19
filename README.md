# Twinge

**A test that can't feel the bug isn't a test.**

Twinge checks a pull request's tests by running them. It runs the PR's new tests against the old code, plants realistic bugs in the changed lines, and only suggests a missing test once that test has been seen to pass on the PR and fail on a bug.

```bash
pip install git+https://github.com/<owner>/twinge
twinge pr https://github.com/<owner>/<repo>/pull/<n>
```

Documentation is being written; see `JUDGES.md` for a five-minute review path.
