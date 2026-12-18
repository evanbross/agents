# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Per-repo review: fetch, check, critique, triage, digest. Nothing here modifies the
project; every artifact lands under this tool's own `runs/` and `state/` folders."""

import json
import logging
import subprocess
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from repo_reviews import agents
from repo_reviews.checks import (
    copy_untracked_files,
    detect_checks,
    failed_prerequisites,
    link_sibling_dirs,
    remove_links,
    run_checks,
)
from repo_reviews.config import ConfigError, ProjectConfig, load_project_config
from repo_reviews.models import CheckResult, Finding, TriageReport
from repo_reviews.shell import run
from repo_reviews.worktrees import remove_worktree

log = logging.getLogger("repo_review")

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git's well-known empty-tree object
FALLBACK_COMMITS = 15


# ai: claude-sonnet-5-5 | 2026-12-17
def review_repo(repo_dir: Path, run_dir: Path, state_dir: Path, incremental: bool) -> Path | None:
    """Review one repo and return the path of its SUMMARY.md, or None if nothing to review."""
    name = repo_dir.name
    if not repo_dir.exists():
        log.warning("[%s] SKIP: %s not found on this machine.", name, repo_dir)
        return None

    config = load_project_config(repo_dir)
    run(["git", "fetch", "origin"], cwd=repo_dir)
    base_branch = config.base_branch or default_branch(repo_dir)
    head_sha = run(["git", "rev-parse", f"origin/{base_branch}"], cwd=repo_dir).stdout.strip()

    state_path = state_dir / f"{name}.json"
    last_sha = _read_watermark(state_path)
    if incremental and last_sha == head_sha:
        log.info("[%s] Up to date at %s.", name, head_sha[:8])
        return None

    scope_prompt = _scope_prompt(repo_dir, head_sha, last_sha, incremental)
    repo_run_dir = run_dir / name
    repo_run_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=f"review_{name}_") as tmp_dir:
        worktree = Path(tmp_dir) / "wt"
        run(["git", "worktree", "add", "--detach", str(worktree), head_sha], cwd=repo_dir)
        links: list[Path] = []
        try:
            links = link_sibling_dirs(repo_dir, worktree, config.sibling_dirs)
            summary_path = _review_in_worktree(
                repo_dir, worktree, repo_run_dir, config, head_sha, scope_prompt
            )
        finally:
            remove_links(links)  # before the temp dir is deleted, so cleanup can't follow a link
            remove_worktree(repo_dir, worktree, Path(tmp_dir))  # not 'git worktree remove': see worktrees.py

    _write_watermark(state_path, head_sha)
    return summary_path


def _review_in_worktree(
    repo_dir: Path, worktree: Path, repo_run_dir: Path, config: ProjectConfig, head_sha: str, scope_prompt: str
) -> Path:
    name = repo_dir.name
    copy_untracked_files(repo_dir, worktree, config.copy_files)

    skipped_reason = ""
    results: list[CheckResult] = []
    check_dir = repo_run_dir / "checks"
    unmet = failed_prerequisites(config, worktree)
    if unmet:
        skipped_reason = f"prerequisite(s) failed: {', '.join(unmet)}"
        log.warning("[%s] Skipping checks: %s", name, skipped_reason)
    else:
        results = run_checks(config.checks or detect_checks(worktree), worktree, check_dir)

    findings: list[Finding] = []
    triage: TriageReport | None = None
    agent_error = ""
    try:
        log.info("[%s] Running critic...", name)
        findings = agents.run_critic(worktree, scope_prompt)
        log.info("[%s] Critic: %d finding(s).", name, len(findings))
        if findings:
            log.info("[%s] Running triage...", name)
            triage = agents.run_triage(worktree, findings)
    except (agents.AgentOutputError, subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        agent_error = f"{type(exc).__name__}: {exc}"
        log.error("[%s] Review agent stage failed: %s", name, agent_error)

    record = {
        "head_sha": head_sha,
        "checks": [{**asdict(result), "passed": result.passed} for result in results],
        "checks_skipped_reason": skipped_reason,
        "findings": [finding.model_dump(mode="json") for finding in findings],
        "triage": triage.model_dump(mode="json") if triage else None,
        "agent_error": agent_error,
    }
    (repo_run_dir / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    summary_path = repo_run_dir / "SUMMARY.md"
    summary_path.write_text(
        _build_summary(worktree, name, head_sha, results, check_dir, triage, skipped_reason, agent_error),
        encoding="utf-8",
    )
    return summary_path


def _build_summary(
    worktree: Path, name: str, head_sha: str, results: list[CheckResult], check_dir: Path,
    triage: TriageReport | None, skipped_reason: str, agent_error: str,
) -> str:
    header = f"# {name} @ {head_sha[:8]} ({datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')})\n\n"
    try:
        body = agents.run_digest(worktree, name, head_sha, results, check_dir, triage, skipped_reason)
    except (agents.AgentOutputError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        # The digest is a convenience: fall back to the raw facts rather than losing the run.
        log.error("[%s] Digest agent failed: %s", name, exc)
        body = _plain_summary(results, triage, skipped_reason) + f"\n\n_Digest agent failed: {exc}_"
    if agent_error:
        body += f"\n\n**Review agents did not finish:** {agent_error}"
    return header + body + "\n"


def _plain_summary(results: list[CheckResult], triage: TriageReport | None, skipped_reason: str) -> str:
    lines = [f"- Checks skipped: {skipped_reason}"] if skipped_reason else []
    lines += [f"- {'PASS' if result.passed else 'FAIL'} {result.name}" for result in results]
    if triage:
        lines += [
            f"- [{item.verdict}] {item.finding.severity} {item.finding.file}:{item.finding.line} {item.finding.issue}"
            for item in triage.triaged
        ]
    return "\n".join(lines) or "Nothing to report."


def _scope_prompt(repo_dir: Path, head_sha: str, last_sha: str | None, incremental: bool) -> str:
    if not incremental:
        return "Review the entire codebase in this repository as it stands at the current commit."
    is_ancestor = bool(last_sha) and run(
        ["git", "merge-base", "--is-ancestor", str(last_sha), head_sha], cwd=repo_dir, check=False
    ).returncode == 0
    base = last_sha if is_ancestor else _fallback_base(repo_dir, head_sha)
    return f"Review the changes in `git diff {base}..{head_sha}` (commit log: `git log -p {base}..{head_sha}`)."


def _fallback_base(repo_dir: Path, head_sha: str) -> str:
    commits = run(["git", "rev-list", f"--max-count={FALLBACK_COMMITS + 1}", head_sha], cwd=repo_dir).stdout.split()
    return commits[-1] if len(commits) == FALLBACK_COMMITS + 1 else EMPTY_TREE_SHA


# ai: claude-sonnet-5-5 | 2026-12-17
def default_branch(repo_dir: Path) -> str:
    """The remote's default branch. origin/HEAD is only set by a fresh `git clone`; a repo whose
    remote was added later (JobHuntAssistant's) has none, so fall back to the usual names."""
    symbolic = run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd=repo_dir, check=False)
    if symbolic.returncode == 0 and symbolic.stdout.strip():
        return symbolic.stdout.strip().removeprefix("origin/")
    for name in ("main", "master"):
        if run(["git", "rev-parse", "--verify", "--quiet", f"origin/{name}"], cwd=repo_dir, check=False).returncode == 0:
            return name
    raise ConfigError(f"Cannot tell {repo_dir.name}'s default branch: set base_branch in its .repo-review.toml")


def _read_watermark(state_path: Path) -> str | None:
    if not state_path.exists():
        return None
    sha = json.loads(state_path.read_text(encoding="utf-8")).get("last_reviewed_sha")
    return sha if isinstance(sha, str) else None


def _write_watermark(state_path: Path, head_sha: str) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({"last_reviewed_sha": head_sha, "updated_at": datetime.now(UTC).isoformat()}, indent=2),
        encoding="utf-8",
    )
