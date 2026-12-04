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
AUDIT_SUBDIR = ".agent-audit"  # watermark + review history, tracked inside each project repo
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


def read_last_reviewed_sha(repo_dir: Path, base_branch: str) -> str | None:
    """Read the watermark straight from origin/<base_branch>, without touching the local checkout."""
    res = run(
        ["git", "show", f"origin/{base_branch}:{AUDIT_SUBDIR}/state.json"],
        cwd=repo_dir,
        check=False,
    )
    if res.returncode != 0:
        return None
    return json.loads(res.stdout).get("last_reviewed_sha")


def write_audit_files(worktree: Path, run_stamp: str, head_sha: str, diff_target: str, findings: list, summary: str) -> None:
    audit_dir = worktree / AUDIT_SUBDIR
    reviews_dir = audit_dir / "reviews"
    reviews_dir.mkdir(parents=True, exist_ok=True)
    (reviews_dir / f"{run_stamp}_{head_sha[:8]}.json").write_text(
        json.dumps({"head_sha": head_sha, "diff_target": diff_target, "findings": findings, "summary": summary}, indent=2)
    )
    (audit_dir / "state.json").write_text(
        json.dumps({"last_reviewed_sha": head_sha, "updated_at": datetime.now(timezone.utc).isoformat()}, indent=2)
    )


def sync_local_checkout(repo_dir: Path, base_branch: str) -> None:
    """Fast-forward the user's actual local checkout after an audit push, so the review
    files show up there too. Skipped (not forced) if they're mid-work: on another branch
    or with uncommitted changes."""
    repo_name = repo_dir.name
    current_branch = run(["git", "branch", "--show-current"], cwd=repo_dir, check=False).stdout.strip()
    if current_branch != base_branch:
        log.info("[%s] Local checkout is on '%s', not '%s'; leaving it alone.", repo_name, current_branch or "(detached)", base_branch)
        return
    if run(["git", "status", "--porcelain"], cwd=repo_dir, check=False).stdout.strip():
        log.info("[%s] Local checkout has uncommitted changes; leaving it alone.", repo_name)
        return
    run(["git", "fetch", "origin", base_branch], cwd=repo_dir, check=False)
    res = run(["git", "merge", "--ff-only", f"origin/{base_branch}"], cwd=repo_dir, check=False)
    if res.returncode == 0:
        log.info("[%s] Fast-forwarded local checkout to %s.", repo_name, base_branch)
    else:
        log.warning("[%s] Could not fast-forward local checkout: %s", repo_name, res.stderr.strip())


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


def audit_repo(repo_dir: Path, base_branch: str) -> None:
    repo_name = repo_dir.name

    if not repo_dir.exists():
        log.warning("[%s] SKIP: %s not found on this machine.", repo_name, repo_dir)
        return

    log.info("[%s] Starting audit.", repo_name)

    log.info("[%s] Fetching from origin...", repo_name)
    run(["git", "fetch", "origin"], cwd=repo_dir)
    head_sha = run(["git", "rev-parse", f"origin/{base_branch}"], cwd=repo_dir).stdout.strip()

    last_sha = read_last_reviewed_sha(repo_dir, base_branch)
    log.info("[%s] HEAD is %s, last reviewed %s.", repo_name, head_sha[:8], last_sha[:8] if last_sha else "never")

    if last_sha == head_sha:
        log.info("[%s] Up to date at %s.", repo_name, head_sha[:8])
        return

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

    num_commits = len(commits.splitlines())
    log.info("[%s] Reviewing %d commit(s) in range %s.", repo_name, num_commits, diff_target)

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
            # 1. Critic Agent (Codex) reviews exact commit range
            log.info("[%s] Running Codex critic (this can take a few minutes)...", repo_name)
            critic_prompt = (
                f"Review the changes in `git diff {diff_target}` (commit log: `git log -p {diff_target}`). "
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
            summary = "No issues found."
            code_changed = False
            log.info("[%s] Critic finished: %d finding(s).", repo_name, len(findings))

            if findings:
                # 2. Triage & Fix Agent (Claude)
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
                    summary = claude_json.get("result") or "Automated audit fixes (no summary returned)."
                    if claude_json.get("is_error"):
                        log.warning(
                            "[%s] Claude triage ended early (%s).",
                            repo_name, claude_json.get("subtype", "error"),
                        )
                        summary += f"\n\n_Note: triage agent stopped early ({claude_json.get('subtype', 'error')}); review this diff carefully._"
                except (json.JSONDecodeError, ValueError):
                    log.warning("[%s] Could not parse Claude triage output; exit code %s.", repo_name, claude_res.returncode)
                    summary = "Automated audit fixes (triage agent output could not be parsed)."
                code_changed = bool(run(["git", "status", "--porcelain"], cwd=worktree).stdout.strip())
                log.info("[%s] Triage finished. Code changed: %s.", repo_name, code_changed)

            # 3. Record this run in the repo's own audit history, and advance the watermark
            # immediately (independent of whether any resulting fix MR gets merged).
            log.info("[%s] Recording audit history and advancing watermark...", repo_name)
            write_audit_files(worktree, run_stamp, head_sha, diff_target, findings, summary)
            run(["git", "add", AUDIT_SUBDIR], cwd=worktree)
            run(["git", "commit", "-m", f"chore(audit): record review of {head_sha[:8]}"], cwd=worktree)
            push_res = run(["git", "push", "origin", f"HEAD:{base_branch}"], cwd=worktree, check=False)
            if push_res.returncode == 0:
                log.info("[%s] Completed audit up to %s.", repo_name, head_sha[:8])
                sync_local_checkout(repo_dir, base_branch)
            else:
                # Common cause: base_branch is protected against direct pushes.
                log.warning(
                    "[%s] Could not push audit history to %s: %s",
                    repo_name, base_branch, push_res.stderr.strip(),
                )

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
                        "--description", summary,
                        "--remove-source-branch",
                    ],
                    cwd=worktree,
                )
                log.info("[%s] MR opened for fix branch %s.", repo_name, fix_branch)

        finally:
            log.debug("[%s] Removing worktree %s.", repo_name, worktree)
            run(["git", "worktree", "remove", "--force", str(worktree)], cwd=repo_dir)


def main() -> None:
    log_file = setup_logging()
    log.info("Starting repo review run. Logging to %s", log_file)
    for repo_dir, base_branch in REPOS:
        try:
            audit_repo(repo_dir, base_branch)
        except Exception:
            # Isolate failures so one broken repo doesn't block the remaining repos
            log.exception("[%s] Audit failed.", repo_dir.name)
    log.info("Repo review run finished.")


if __name__ == "__main__":
    main()
