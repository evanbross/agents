# Repo Reviews

Nightly agentic code review for a set of local repos. For each configured repo, it:

1. Fetches `origin` and diffs the base branch against the last reviewed commit (recorded
   in `.agent-audit/state.json`, tracked inside each project repo).
2. Runs a **Codex** critic agent (read-only) over that diff to find real bugs, security
   flaws, race conditions, or edge cases.
3. If findings come back, runs a **Claude** triage/fix agent in an isolated git worktree
   to verify each finding, discard false positives, and fix legitimate bugs.
4. Records the run (findings + summary) under `.agent-audit/reviews/` and advances the
   watermark by pushing directly to the base branch.
5. If code changed, runs the repo's detected test command (pytest or `npm test`) as a
   deterministic gate, then pushes a fix branch and opens a GitLab MR via `glab`.
6. Fast-forwards your local checkout to match, as long as it's on the base branch with a
   clean working tree — so the audit files show up there too, not just on the remote.

## Configuration

Edit `REPO_BRANCHES` in `repo_review.py`: maps each repo's directory name (resolved
relative to `SCAN_BASE`, two levels up from this script) to its base branch.

## Requirements

- `git`, with push access to each repo's base branch (or MR creation permission if the
  branch is protected)
- `codex` CLI on `PATH`
- `claude` CLI on `PATH`
- `glab` CLI on `PATH`, authenticated against the relevant GitLab instance

## Running

```
python repo_review.py
```

Logs go to `logs/<timestamp>.log` (console shows INFO+, the file captures DEBUG+,
including every subprocess command run).

## Audit trail

Each repo gets its own `.agent-audit/` directory, committed alongside the code:

- `.agent-audit/state.json` — watermark (`last_reviewed_sha`) for incremental reviews
- `.agent-audit/reviews/<timestamp>_<sha>.json` — findings and summary for that run
