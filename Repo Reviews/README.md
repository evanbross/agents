# Repo Reviews

Nightly, verify-only agentic review for a set of local repos. Nothing is pushed and no
project file is modified; fixing is a separate, deliberate action. For each repo in
`repos.toml` it:

1. Fetches `origin` and checks out the base branch into a throwaway worktree.
2. Runs the repo's **prerequisites** (e.g. "is the database up"); if one fails, the checks
   are skipped and the report says why.
3. Runs every configured **check** (tests, linters) as plain subprocesses, all of them even
   when one fails, saving each one's output.
4. Runs a **Codex** critic (read-only) over the whole project, or just new commits with
   `--incremental`.
5. Runs a **Claude** triage agent (read-only) that marks each finding `confirmed`,
   `false_positive` or `unclear`, with evidence and a suggested fix.
6. Runs a **Claude** digest agent that writes the morning briefing.

Results land in `runs/<timestamp>/SUMMARY.md` (all repos) and `runs/<timestamp>/<repo>/`
(`SUMMARY.md`, `run.json`, `checks/*.txt`). Watermarks for `--incremental` live in `state/`.

## Configuration

`repos.toml` lists the repo directory names. Each project may add a `.repo-review.toml` at its
root (see JobHuntAssistant's for an example) with `base_branch`, `prerequisites`, `checks`
and `copy_files`. Without one, the base branch comes from `origin/HEAD` and the check is
auto-detected (pytest or `npm test`).

## Requirements

- `git` with read access to each repo's `origin`
- `codex` CLI on `PATH`
- `claude` CLI on `PATH`

## Running

```
uv run python cli.py run                # whole project
uv run python cli.py run --incremental  # commits since the last run
```

Logs go to `logs/<timestamp>.log` (console shows INFO+, the file captures DEBUG+,
including every subprocess command run).

## Review GUI

```
cd ui && npm install && npm run build   # once, and after UI changes
uv run python cli.py gui                # http://repo-reviews.localhost via the dev Caddy, or http://127.0.0.1:5055 (loopback only)
```

The server ingests new `runs/` folders into `reviews.db` (an index; the run files stay the
record) and serves the UI. **Issues** lists findings across all nights with a status you
set (open, in progress, fixed, dismissed) that persists; a fixed issue that reappears
reopens. **Runs** shows each night's checks (with output) and the digest. For UI
development run `npm run dev` in `ui/` (proxies `/api` to the server).

## Single executable (spike)

```
cd ui && npm run build && cd ..
uv run pyinstaller --onefile --name repo-reviews --add-data "ui/dist;ui_dist" cli.py
dist/repo-reviews.exe --home <folder with repos.toml> run     # or: gui
```

The exe bundles Python and the built UI (about 18 MB). It still needs `git`, `claude` and
`codex` on `PATH`. Data (`runs/`, `state/`, `logs/`, `reviews.db`) goes in `--home`, default
the exe's own folder. `repos.toml` may set `scan_base` to the folder that holds the repos.

### The friendly name

`gui` registers `repo-reviews.localhost` with the dev Caddy (the `../infra` stack) the same way
the other apps do, and deregisters on exit. If Caddy isn't running, the GUI still works at
`127.0.0.1:5055` and the route is added when Caddy comes back. The server itself stays bound to
loopback because the UI can start agents; Caddy reaches it through `host.docker.internal`.

Requests are accepted only for the hostnames in `repo_reviews/network.py`. Any other `Host` gets a
421, which is what stops a DNS-rebinding page from driving the API through your browser.

### Resolve: the approval step

"Resolve with agent" commits the agent's change on its own branch and then **stops** (state "Waiting
for your approval"). Nothing runs until you click "Approve and run checks": the project's checks
execute the code the agent wrote, with the project's `.env` and network access, so you read the diff
first. "Reject" returns the issue to Open and leaves the branch and worktree for you to inspect or
delete. A pending approval counts as the issue's one live attempt and survives a server restart.
