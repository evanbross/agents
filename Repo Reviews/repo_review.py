import argparse
import json
import logging
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# 1. Configure your local repo paths and each repo's base branch
SCAN_BASE = Path(__file__).resolve().parents[2]  # this script lives at SCAN_BASE/agents/Repo Reviews/
REPO_BRANCHES = {
    "CostcoPrices": "master",
    "Dev-Standards": "main",
    "infra": "main",
}
REPOS = [(SCAN_BASE / name, branch) for name, branch in REPO_BRANCHES.items()]
REVIEWS_SUBDIR = Path("docs") / "reviews"  # watermark + review history, local-only, never committed
LOG_DIR = Path(__file__).resolve().parent / "logs"

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "issue": {"type": "string"},
                    "rationale": {"type": "string"},
                },
                "required": ["severity", "file", "line", "issue", "rationale"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["findings"],
    "additionalProperties": False,
}

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git's well-known empty-tree object

log = logging.getLogger("repo_review")


def setup_logging() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    log.setLevel(logging.DEBUG)

    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%H:%M:%S"))

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))

    log.addHandler(console)
    log.addHandler(file_handler)
    return log_file


def run(cmd: list[str], cwd: Path, check: bool = True, timeout: float | None = None) -> subprocess.CompletedProcess:
    log.debug("$ %s  (cwd=%s)", " ".join(cmd), cwd)
    try:
        result = subprocess.run(
            cmd, cwd=cwd, text=True, capture_output=True, check=False,
            stdin=subprocess.DEVNULL,  # never let a child block this unattended script waiting on input
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        log.error("Command timed out after %ss: %s", timeout, " ".join(cmd))
        raise
    except FileNotFoundError as exc:
        log.error("Executable not found: '%s' is not installed or not on PATH.", cmd[0])
        raise FileNotFoundError(f"'{cmd[0]}' is not installed or not on PATH") from exc
    if result.stdout:
        log.debug("stdout: %s", result.stdout.strip())
    if result.stderr:
        log.debug("stderr: %s", result.stderr.strip())
    if check and result.returncode != 0:
        log.error("Command failed (exit %s): %s\n%s", result.returncode, " ".join(cmd), result.stderr.strip())
        raise subprocess.CalledProcessError(result.returncode, cmd, result.stdout, result.stderr)
    return result


def read_last_reviewed_sha(repo_dir: Path) -> str | None:
    """Read the watermark from the local, uncommitted docs/reviews/state.json."""
    state_path = repo_dir / REVIEWS_SUBDIR / "state.json"
    if not state_path.exists():
        return None
    return json.loads(state_path.read_text()).get("last_reviewed_sha")


def write_review_files(repo_dir: Path, run_stamp: str, head_sha: str, diff_target: str, findings: list, summary: str) -> None:
    """Write the review record straight into the real local checkout (not the throwaway
    worktree), and never git-add/commit it: these are local-only, uncommitted files."""
    reviews_dir = repo_dir / REVIEWS_SUBDIR
    reviews_dir.mkdir(parents=True, exist_ok=True)
    (reviews_dir / f"{run_stamp}_{head_sha[:8]}.json").write_text(
        json.dumps({"head_sha": head_sha, "diff_target": diff_target, "findings": findings, "summary": summary}, indent=2)
    )
    (reviews_dir / "state.json").write_text(
        json.dumps({"last_reviewed_sha": head_sha, "updated_at": datetime.now(timezone.utc).isoformat()}, indent=2)
    )


def fallback_base(repo_dir: Path, head_sha: str, max_commits: int = 15) -> str:
    """Base commit for reviewing the most recent max_commits commits, falling back to
    the empty tree if the repo has fewer than that many commits of history."""
    rev_list = run(["git", "rev-list", f"--max-count={max_commits + 1}", head_sha], cwd=repo_dir).stdout.strip().splitlines()
    return rev_list[-1] if len(rev_list) == max_commits + 1 else EMPTY_TREE_SHA


def detect_test_command(worktree: Path) -> list[str] | None:
    """Auto-detect deterministic test runner for Python or TS/JS repos."""
    if (worktree / "pyproject.toml").exists() or (worktree / "pytest.ini").exists():
        return ["pytest"]
    pkg_json = worktree / "package.json"
    if pkg_json.exists():
        scripts = json.loads(pkg_json.read_text()).get("scripts", {})
        if "test" in scripts:
            return ["npm", "test"]
    return None


def audit_repo(repo_dir: Path, base_branch: str, incremental: bool) -> None:
    repo_name = repo_dir.name

    if not repo_dir.exists():
        log.warning("[%s] SKIP: %s not found on this machine.", repo_name, repo_dir)
        return

    log.info("[%s] Starting audit (%s).", repo_name, "incremental" if incremental else "whole project")

    log.info("[%s] Fetching from origin...", repo_name)
    run(["git", "fetch", "origin"], cwd=repo_dir)
    head_sha = run(["git", "rev-parse", f"origin/{base_branch}"], cwd=repo_dir).stdout.strip()

    last_sha = read_last_reviewed_sha(repo_dir)
    log.info("[%s] HEAD is %s, last reviewed %s.", repo_name, head_sha[:8], last_sha[:8] if last_sha else "never")

    if last_sha == head_sha:
        log.info("[%s] Up to date at %s.", repo_name, head_sha[:8])
        return

    diff_target = None
    if incremental:
        # Verify last_sha is still an ancestor (handles force-pushes/rebases cleanly)
        is_ancestor = False
        if last_sha:
            res = run(["git", "merge-base", "--is-ancestor", last_sha, head_sha], cwd=repo_dir, check=False)
            is_ancestor = res.returncode == 0

        diff_target = f"{last_sha}..{head_sha}" if is_ancestor else f"{fallback_base(repo_dir, head_sha)}..{head_sha}"
        commits = run(["git", "log", diff_target, "--oneline"], cwd=repo_dir).stdout.strip()
        if not commits:
            log.info("[%s] No commits in range %s.", repo_name, diff_target)
            return
        log.info("[%s] Reviewing %d commit(s) in range %s.", repo_name, len(commits.splitlines()), diff_target)
    else:
        log.info("[%s] Reviewing whole project at %s.", repo_name, head_sha[:8])

    now_utc = datetime.now(timezone.utc)
    run_stamp = now_utc.strftime("%Y%m%d_%H%M%S")
    fix_branch = f"agent-audit/{now_utc.strftime('%Y-%m-%d-%H%M')}"

    with tempfile.TemporaryDirectory(prefix=f"audit_{repo_name}_") as tmp_dir:
        worktree = Path(tmp_dir) / "wt"
        schema_path = Path(tmp_dir) / "schema.json"
        review_path = Path(tmp_dir) / "review.json"
        schema_path.write_text(json.dumps(REVIEW_SCHEMA))

        log.debug("[%s] Creating worktree at %s on branch %s.", repo_name, worktree, fix_branch)
        run(["git", "worktree", "add", "-b", fix_branch, str(worktree), head_sha], cwd=repo_dir)

        try:
            # 1. Critic Agent (Codex): whole project by default, or just the commit range with --incremental
            log.info("[%s] Running Codex critic (this can take a few minutes)...", repo_name)
            if incremental:
                critic_prompt = (
                    f"Review the changes in `git diff {diff_target}` (commit log: `git log -p {diff_target}`). "
                    "Identify real bugs, security flaws, race conditions, or edge cases. Ignore style nitpicks."
                )
            else:
                critic_prompt = (
                    "Review the entire codebase in this repository as it stands at the current commit. "
                    "Identify real bugs, security flaws, race conditions, or edge cases. Ignore style nitpicks."
                )
            run(
                [
                    "codex", "exec",
                    "--sandbox", "read-only",
                    "--output-schema", str(schema_path),
                    "-o", str(review_path),
                    critic_prompt,
                ],
                cwd=worktree,
                timeout=1200,  # 20 min
            )

            findings = json.loads(review_path.read_text()).get("findings", [])
            analysis = "No issues found."
            code_changed = False
            log.info("[%s] Critic finished: %d finding(s).", repo_name, len(findings))

            if findings:
                # 2. Triage & Fix Agent (Claude): verifies findings, fixes real bugs, and
                # writes its own analysis of the critic's review to a dedicated file.
                log.info("[%s] Running Claude triage/fix agent (this can take a while)...", repo_name)
                triage_prompt = (
                    f"Analyze these code review findings:\n{json.dumps(findings, indent=2)}\n\n"
                    "Inspect the code to verify each finding. Discard false positives. "
                    "Fix legitimate high/medium bugs and add tests. "
                    "You have no shell access, so do not try to run the test suite yourself "
                    "(it will be run automatically after you finish). "
                    "Output a concise markdown summary of fixed vs. rejected items."
                )
                # TODO: run this step in a network-disabled, worktree-only container so Bash can be
                # safely re-enabled (lets Claude self-verify fixes instead of relying solely on the
                # post-hoc test gate below).
                claude_res = run(
                    [
                        "claude", "-p", triage_prompt,
                        "--allowedTools", "Read,Edit,Write,Grep,Glob",
                        "--max-turns", "25",
                        "--output-format", "json",
                    ],
                    cwd=worktree,
                    timeout=1800,  # 30 min
                    check=False,  # a bad/incomplete result (e.g. max-turns) shouldn't discard real edits already made
                )
                try:
                    claude_json = json.loads(claude_res.stdout)
                    analysis = claude_json.get("result") or "Automated audit analysis (no summary returned)."
                    if claude_json.get("is_error"):
                        log.warning(
                            "[%s] Claude triage ended early (%s).",
                            repo_name, claude_json.get("subtype", "error"),
                        )
                        analysis += f"\n\n_Note: triage agent stopped early ({claude_json.get('subtype', 'error')}); review this diff carefully._"
                except (json.JSONDecodeError, ValueError):
                    log.warning("[%s] Could not parse Claude triage output; exit code %s.", repo_name, claude_res.returncode)
                    analysis = "Automated audit analysis (triage agent output could not be parsed)."
                code_changed = bool(run(["git", "status", "--porcelain"], cwd=worktree).stdout.strip())
                log.info("[%s] Triage finished. Code changed: %s.", repo_name, code_changed)

                analysis_path = repo_dir / REVIEWS_SUBDIR / f"claude_review_analysis_{run_stamp}.md"
                analysis_path.parent.mkdir(parents=True, exist_ok=True)
                analysis_path.write_text(
                    f"# Claude review analysis — {repo_name} ({now_utc.strftime('%Y-%m-%d')})\n\n"
                    f"Reviewed commit: `{head_sha}`\n\n{analysis}\n"
                )
                log.info("[%s] Wrote %s.", repo_name, analysis_path)

            # 3. Record this run locally. Never git-add/commit/push these review files;
            # they're uncommitted local history only, so the runner never re-audits itself.
            log.info("[%s] Recording review locally...", repo_name)
            write_review_files(repo_dir, run_stamp, head_sha, diff_target or f"whole-project@{head_sha}", findings, analysis)
            log.info("[%s] Completed audit up to %s.", repo_name, head_sha[:8])

            # 4. Deterministic gate & MR for the actual code fix, if any
            if code_changed:
                test_cmd = detect_test_command(worktree)
                if test_cmd:
                    log.info("[%s] Running tests: %s", repo_name, " ".join(test_cmd))
                    run(test_cmd, cwd=worktree)
                    log.info("[%s] Tests passed.", repo_name)
                else:
                    log.info("[%s] No test command detected; skipping test gate.", repo_name)
                run(["git", "add", "-A"], cwd=worktree)
                run(["git", "commit", "-m", f"chore(audit): automated fixes ({run_stamp})"], cwd=worktree)
                log.info("[%s] Pushing fix branch %s and opening MR...", repo_name, fix_branch)
                run(["git", "push", "-u", "origin", fix_branch], cwd=worktree)
                run(
                    [
                        "glab", "mr", "create",
                        "--source-branch", fix_branch,
                        "--target-branch", base_branch,
                        "--title", f"Agentic Audit Fixes ({now_utc.strftime('%Y-%m-%d')})",
                        "--description", analysis,
                        "--remove-source-branch",
                    ],
                    cwd=worktree,
                )
                log.info("[%s] MR opened for fix branch %s.", repo_name, fix_branch)

        finally:
            log.debug("[%s] Removing worktree %s.", repo_name, worktree)
            run(["git", "worktree", "remove", "--force", str(worktree)], cwd=repo_dir)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Nightly agentic code review for configured repos.")
    parser.add_argument(
        "--incremental",
        action="store_true",
        help="Review only commits since the last reviewed sha, instead of the whole project (the default).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    log_file = setup_logging()
    log.info(
        "Starting repo review run (%s). Logging to %s",
        "incremental" if args.incremental else "whole project", log_file,
    )
    for repo_dir, base_branch in REPOS:
        try:
            audit_repo(repo_dir, base_branch, args.incremental)
        except Exception:
            # Isolate failures so one broken repo doesn't block the remaining repos
            log.exception("[%s] Audit failed.", repo_dir.name)
    log.info("Repo review run finished.")


if __name__ == "__main__":
    main()
