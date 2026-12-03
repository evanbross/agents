import json
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# 1. Configure your local repo paths
SCAN_BASE = Path(__file__).resolve().parents[2]  # this script lives at SCAN_BASE/agents/Repo Reviews/
REPO_NAMES = ["CostcoPrices", "Dev-Standards", "infra"]
REPOS = [SCAN_BASE / name for name in REPO_NAMES]
BASE_BRANCH = "main"
AUDIT_SUBDIR = ".agent-audit"  # watermark + review history, tracked inside each project repo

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


def run(cmd: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, check=check)


def read_last_reviewed_sha(repo_dir: Path) -> str | None:
    """Read the watermark straight from origin/BASE_BRANCH, without touching the local checkout."""
    res = run(
        ["git", "show", f"origin/{BASE_BRANCH}:{AUDIT_SUBDIR}/state.json"],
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


def audit_repo(repo_dir: Path) -> None:
    if not repo_dir.exists():
        print(f"[SKIP] {repo_dir} not found on this machine.")
        return

    repo_name = repo_dir.name

    run(["git", "fetch", "origin"], cwd=repo_dir)
    head_sha = run(["git", "rev-parse", f"origin/{BASE_BRANCH}"], cwd=repo_dir).stdout.strip()

    last_sha = read_last_reviewed_sha(repo_dir)

    if last_sha == head_sha:
        print(f"[{repo_name}] Up to date at {head_sha[:8]}.")
        return

    # Verify last_sha is still an ancestor (handles force-pushes/rebases cleanly)
    is_ancestor = False
    if last_sha:
        res = run(["git", "merge-base", "--is-ancestor", last_sha, head_sha], cwd=repo_dir, check=False)
        is_ancestor = res.returncode == 0

    diff_target = f"{last_sha}..{head_sha}" if is_ancestor else f"{head_sha}~15..{head_sha}"
    commits = run(["git", "log", diff_target, "--oneline"], cwd=repo_dir).stdout.strip()
    if not commits:
        print(f"[{repo_name}] No commits in range {diff_target}.")
        return

    now_utc = datetime.now(timezone.utc)
    run_stamp = now_utc.strftime("%Y%m%d_%H%M%S")
    fix_branch = f"agent-audit/{now_utc.strftime('%Y-%m-%d-%H%M')}"

    with tempfile.TemporaryDirectory(prefix=f"audit_{repo_name}_") as tmp_dir:
        worktree = Path(tmp_dir) / "wt"
        schema_path = Path(tmp_dir) / "schema.json"
        review_path = Path(tmp_dir) / "review.json"
        schema_path.write_text(json.dumps(REVIEW_SCHEMA))

        run(["git", "worktree", "add", "-b", fix_branch, str(worktree), head_sha], cwd=repo_dir)

        try:
            # 1. Critic Agent (Codex) reviews exact commit range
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
            )

            findings = json.loads(review_path.read_text()).get("findings", [])
            summary = "No issues found."
            code_changed = False

            if findings:
                # 2. Triage & Fix Agent (Claude)
                triage_prompt = (
                    f"Analyze these code review findings:\n{json.dumps(findings, indent=2)}\n\n"
                    "Inspect the code to verify each finding. Discard false positives. "
                    "Fix legitimate high/medium bugs, add tests, and run the test suite. "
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
                )
                summary = json.loads(claude_res.stdout).get("result", "Automated audit fixes.")
                code_changed = bool(run(["git", "status", "--porcelain"], cwd=worktree).stdout.strip())

            # 3. Record this run in the repo's own audit history, and advance the watermark
            # immediately (independent of whether any resulting fix MR gets merged).
            write_audit_files(worktree, run_stamp, head_sha, diff_target, findings, summary)
            run(["git", "add", AUDIT_SUBDIR], cwd=worktree)
            run(["git", "commit", "-m", f"chore(audit): record review of {head_sha[:8]}"], cwd=worktree)
            push_res = run(["git", "push", "origin", f"HEAD:{BASE_BRANCH}"], cwd=worktree, check=False)
            if push_res.returncode == 0:
                print(f"[{repo_name}] Completed audit up to {head_sha[:8]}.")
            else:
                # Common cause: BASE_BRANCH is protected against direct pushes.
                print(f"[{repo_name}] WARNING: could not push audit history to {BASE_BRANCH}: {push_res.stderr.strip()}")

            # 4. Deterministic gate & MR for the actual code fix, if any
            if code_changed:
                test_cmd = detect_test_command(worktree)
                if test_cmd:
                    run(test_cmd, cwd=worktree)
                run(["git", "add", "-A"], cwd=worktree)
                run(["git", "commit", "-m", f"chore(audit): automated fixes ({run_stamp})"], cwd=worktree)
                run(["git", "push", "-u", "origin", fix_branch], cwd=worktree)
                run(
                    [
                        "glab", "mr", "create",
                        "--source-branch", fix_branch,
                        "--target-branch", BASE_BRANCH,
                        "--title", f"Agentic Audit Fixes ({now_utc.strftime('%Y-%m-%d')})",
                        "--description", summary,
                        "--remove-source-branch",
                    ],
                    cwd=worktree,
                )

        finally:
            run(["git", "worktree", "remove", "--force", str(worktree)], cwd=repo_dir)


def main() -> None:
    for repo in REPOS:
        try:
            audit_repo(repo)
        except Exception as exc:
            # Isolate failures so one broken repo doesn't block the remaining repos
            print(f"[{repo.name}] Audit failed: {exc}")


if __name__ == "__main__":
    main()
