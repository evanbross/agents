# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Resolve a review issue: a worktree on an evan- branch, then either a headless fix agent or
a Claude Code session opened for you. Nothing here pushes, and nothing touches the project's
own checkout: all work happens in the worktree, and the result is a local commit to review."""

import json
import logging
import re
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from repo_reviews.checks import copy_untracked_files, link_sibling_dirs, run_checks
from repo_reviews.config import load_project_config
from repo_reviews.pipeline import default_branch
from repo_reviews.shell import resolve_executable, run
from repo_reviews.store import (
    IssueStatus,
    ResolutionActiveError,
    ResolutionMode,
    ResolutionState,
    ReviewStore,
    connect,
)
from repo_reviews.worktrees import (
    UnsafeWorktreePathError,
    branch_has_work,
    delete_branch,
    remove_worktree,
)

log = logging.getLogger("repo_review")

AGENT_TIMEOUT_SECONDS = 45 * 60
AGENT_MAX_TURNS = 40
AGENT_TOOLS = "Read,Grep,Glob,Edit,Write"
TITLE_MAX_CHARS = 72


# Outcomes after which the worktree is no longer needed. Not here: awaiting_approval (the checks will
# still run in it) and opened (your interactive console is using it).
CLEANUP_STATES = frozenset({
    ResolutionState.READY_FOR_REVIEW, ResolutionState.NO_CHANGES, ResolutionState.FAILED,
    ResolutionState.CANCELLED, ResolutionState.REJECTED,
})


class ResolveError(Exception):
    """A resolution could not be started; the message is safe to show to the user."""


def agent_command(prompt: str) -> list[str]:
    """The headless agent's command line. Restriction is by construction, not by allowlist:
    --allowedTools only pre-approves tools, and anything else falls back to the user's own
    settings (a live run found PowerShell, Gmail and Drive tools all reachable that way).
    Here the agent is given only file tools (--tools); acceptEdits approves edits inside its
    working directory only, and anything else (outside paths, other tools) cannot be
    approved in a headless run, so it is denied. No MCP servers or user settings are loaded.
    It has no shell, so it cannot push or reach the network; the checks run after it."""
    return [
        "claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
        "--tools", AGENT_TOOLS, "--permission-mode", "acceptEdits",
        "--strict-mcp-config", "--setting-sources", "project", "--disable-slash-commands",
        "--max-turns", str(AGENT_MAX_TURNS),
    ]


def build_prompt(issue: sqlite3.Row, check_commands: list[str]) -> str:
    """The task handed to the agent (and to an interactive session as a file)."""
    checks = "\n".join(f"- {command}" for command in check_commands) or "- (none configured)"
    return (
        f"Fix one issue found by an overnight code review of the {issue['iss_repo']} repository.\n\n"
        f"Issue: {issue['iss_text']}\n"
        f"Where: {issue['iss_file']}:{issue['iss_line']} (severity {issue['iss_severity']})\n"
        f"Why it matters: {issue['iss_rationale']}\n"
        f"What triage found in the code: {issue['iss_evidence'] or '(not triaged)'}\n"
        f"Suggested approach: {issue['iss_suggested_fix'] or '(none)'}\n\n"
        "Rules:\n"
        "- Read the code first and confirm the issue is real. If it is not, change nothing and say why.\n"
        "- Make the smallest change that fixes it, and add or update a test that fails without the fix.\n"
        "- Follow the project's own CLAUDE.md / AGENTS.md and its coding standards.\n"
        "- Do not touch unrelated files. Do not try to commit or push; the tool commits your changes afterwards.\n"
        "- You cannot run commands. After you finish, the tool commits your change; once the user has\n"
        "  reviewed it and approved, it runs these checks:\n"
        f"{checks}\n"
        "  so write the change and the test carefully enough that they will pass.\n"
        "Finish with a short summary of what you changed and why."
    )


class Resolver:
    def __init__(self, scan_base: Path, work_dir: Path, resolutions_dir: Path, db_path: Path) -> None:
        self._scan_base = scan_base
        self._work_dir = work_dir
        self._resolutions_dir = resolutions_dir
        self._db_path = db_path
        self._processes: dict[int, subprocess.Popen[str]] = {}
        self._cancelled: set[int] = set()
        self._lock = threading.Lock()
        with self._store() as store:
            failed = store.fail_stale_resolutions(_now())
        if failed:
            log.warning("Marked %d resolution(s) failed: the server restarted while they ran.", failed)
        # Leftovers from before cleanup existed, or from a cleanup that failed. In the background: a
        # worktree with a .venv takes seconds to delete and the GUI shouldn't wait for that.
        threading.Thread(target=self._sweep_leftover_worktrees, name="worktree-sweep", daemon=True).start()

    @contextmanager
    def _store(self) -> Iterator[ReviewStore]:
        conn = connect(self._db_path)
        try:
            yield ReviewStore(conn)
            conn.commit()
        finally:
            conn.close()

    # ai: claude-sonnet-5-5 | 2026-12-18
    def _sweep_leftover_worktrees(self) -> None:
        with self._store() as store:
            settled = store.list_settled_resolutions()
        for row in settled:
            if Path(str(row["rsl_worktree"])).exists():
                self._cleanup(
                    str(row["iss_repo"]), ResolutionState(row["rsl_state"]), str(row["rsl_branch"]),
                    str(row["rsl_worktree"]), str(row["rsl_base_sha"]),
                )

    # ai: claude-sonnet-5-5 | 2026-12-18
    def _cleanup(self, repo_name: str, state: ResolutionState, branch: str, worktree: str, base_sha: str) -> None:
        """Remove a finished resolution's worktree, and its branch unless the branch holds work worth
        keeping: a commit on ready_for_review/failed/cancelled stays (it is the deliverable or a work
        product); an empty branch, or one you rejected, goes (a rejected commit's sha stays recorded).
        A cleanup problem is logged, never raised: it must not turn a good result into a failure."""
        repo_dir = self._scan_base / repo_name
        try:
            remove_worktree(repo_dir, Path(worktree), self._work_dir)
            if state is ResolutionState.REJECTED or not branch_has_work(repo_dir, branch, base_sha):
                delete_branch(repo_dir, branch)
        except (UnsafeWorktreePathError, subprocess.SubprocessError, OSError) as exc:
            log.warning("Could not clean up resolution worktree %s: %s", worktree, exc)

    # ai: claude-sonnet-5-5 | 2026-12-17
    def start(self, issue_id: int, mode: ResolutionMode) -> int:
        """Create the worktree and branch, record the resolution, and launch it. Returns its id."""
        with self._store() as store:
            issue = store.get_issue(issue_id)
            head_sha = store.issue_head_sha(issue_id)
        if issue is None:
            raise ResolveError("Issue not found")
        repo_dir = self._scan_base / str(issue["iss_repo"])
        if not repo_dir.is_dir():
            raise ResolveError(f"Repo folder not found: {repo_dir}")

        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        slug = re.sub(r"[^a-z0-9]+", "-", str(issue["iss_repo"]).lower()).strip("-")
        branch = f"evan-fix-{slug}-issue-{issue_id}-{stamp}"
        worktree = self._work_dir / f"{slug}-issue-{issue_id}-{stamp}"
        base_sha = self._base_commit(repo_dir, head_sha)

        initial = ResolutionState.QUEUED if mode is ResolutionMode.AGENT else ResolutionState.OPENED
        try:
            with self._store() as store:
                resolution_id = store.create_resolution(
                    issue_id, mode, initial, branch, str(worktree), base_sha, _now()
                )
                store.set_issue_status(issue_id, IssueStatus.IN_PROGRESS)
        except ResolutionActiveError as exc:
            raise ResolveError("This issue already has a resolution running") from exc

        try:
            self._work_dir.mkdir(parents=True, exist_ok=True)
            run(["git", "worktree", "add", "-b", branch, str(worktree), base_sha], cwd=repo_dir)
            config = load_project_config(repo_dir)
            copy_untracked_files(repo_dir, worktree, config.copy_files)
            link_sibling_dirs(repo_dir, worktree, config.sibling_dirs)  # shared by later resolutions, so kept
            task_dir = self._resolutions_dir / str(resolution_id)
            task_dir.mkdir(parents=True, exist_ok=True)
            prompt = build_prompt(issue, [" ".join(check.command) for check in config.checks])
            (task_dir / "task.md").write_text(prompt, encoding="utf-8")
            if mode is ResolutionMode.INTERACTIVE:
                self._open_terminal(resolution_id, worktree, task_dir / "task.md", task_dir)
            else:
                threading.Thread(
                    target=self._run_agent, args=(resolution_id, worktree, prompt), daemon=True
                ).start()
        except (subprocess.CalledProcessError, OSError, NotImplementedError) as exc:
            self._finish(resolution_id, ResolutionState.FAILED, error=f"Could not start: {exc}")
            raise ResolveError(f"Could not start the resolution: {type(exc).__name__}") from exc
        return resolution_id

    def approve(self, resolution_id: int) -> None:
        """You have read the diff: run the project's checks on the committed change."""
        with self._store() as store:
            resolution = store.get_resolution(resolution_id)
            if resolution is None:
                raise ResolveError("Resolution not found")
            if not store.transition_resolution(
                resolution_id, ResolutionState.AWAITING_APPROVAL, ResolutionState.CHECKING
            ):
                raise ResolveError("This resolution is not waiting for approval")
            issue = store.get_issue(int(resolution["rsl_iss_id"]))
        if issue is None:
            self._finish(resolution_id, ResolutionState.FAILED, error="The issue no longer exists")
            raise ResolveError("The issue for this resolution no longer exists")
        repo_dir = self._scan_base / str(issue["iss_repo"])
        threading.Thread(
            target=self._run_checks, args=(resolution_id, repo_dir, Path(str(resolution["rsl_worktree"]))), daemon=True
        ).start()

    def reject(self, resolution_id: int) -> None:
        """You read the diff and don't want it: the issue goes back to open. The branch and
        worktree are left for you to inspect or delete."""
        with self._store() as store:
            if store.get_resolution(resolution_id) is None:
                raise ResolveError("Resolution not found")
            if not store.transition_resolution(
                resolution_id, ResolutionState.AWAITING_APPROVAL, ResolutionState.REJECTED
            ):
                raise ResolveError("This resolution is not waiting for approval")
        self._finish(resolution_id, ResolutionState.REJECTED)

    # ai: claude-sonnet-5-5 | 2026-12-17
    def _run_checks(self, resolution_id: int, repo_dir: Path, worktree: Path) -> None:
        """Background worker for an approved resolution; same boundary rule as _run_agent."""
        try:
            config = load_project_config(repo_dir)
            results = run_checks(config.checks, worktree, self._resolutions_dir / str(resolution_id) / "checks")
            checks_json = json.dumps([{**asdict(r), "passed": r.passed} for r in results])
            self._finish(resolution_id, ResolutionState.READY_FOR_REVIEW, checks_json=checks_json)
        except Exception as exc:
            log.exception("Checks for resolution %d failed to run.", resolution_id)
            self._finish(resolution_id, ResolutionState.FAILED, error=f"{type(exc).__name__}: {exc}")

    def cancel(self, resolution_id: int) -> bool:
        with self._lock:
            process = self._processes.get(resolution_id)
            if process is None:
                return False
            self._cancelled.add(resolution_id)
        process.kill()
        return True

    def transcript(self, resolution_id: int, after: int) -> tuple[list[object], int]:
        """Events from line *after* onward, and the index to ask for next time."""
        path = self._resolutions_dir / str(resolution_id) / "transcript.jsonl"
        if not path.is_file():
            return [], after
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        events: list[object] = []
        for line in lines[after:]:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                events.append({"type": "raw", "text": line})
        return events, len(lines)

    def diff(self, resolution_id: int) -> str | None:
        with self._store() as store:
            resolution = store.get_resolution(resolution_id)
            issue = store.get_issue(int(resolution["rsl_iss_id"])) if resolution else None
        if resolution is None or issue is None or not resolution["rsl_commit_sha"]:
            return None
        repo_dir = self._scan_base / str(issue["iss_repo"])
        result = run(["git", "diff", resolution["rsl_base_sha"], resolution["rsl_commit_sha"]], cwd=repo_dir)
        return result.stdout

    @staticmethod
    def _base_commit(repo_dir: Path, head_sha: str | None) -> str:
        """The commit the issue was reported against, if still reachable; else the base branch tip."""
        if head_sha and run(["git", "cat-file", "-e", f"{head_sha}^{{commit}}"], cwd=repo_dir, check=False).returncode == 0:
            return head_sha
        try:
            return run(["git", "rev-parse", f"origin/{default_branch(repo_dir)}"], cwd=repo_dir).stdout.strip()
        except subprocess.CalledProcessError as exc:
            raise ResolveError("Could not find a commit to start from") from exc

    @staticmethod
    def _open_terminal(resolution_id: int, worktree: Path, task_file: Path, task_dir: Path) -> None:
        if sys.platform != "win32":
            raise NotImplementedError("interactive mode opens a Windows console; not implemented elsewhere")
        launcher = task_dir / "open.cmd"
        launcher.write_text(
            f'@echo off\r\ncd /d "{worktree}"\r\nclaude "Read {task_file} and carry out the task it describes."\r\n',
            encoding="utf-8",
        )
        subprocess.Popen(
            ["cmd", "/c", "start", f"Resolve issue (resolution {resolution_id})", "cmd", "/k", str(launcher)],
            stdin=subprocess.DEVNULL,
        )

    def _finish(
        self, resolution_id: int, state: ResolutionState, error: str = "", commit_sha: str | None = None,
        model: str | None = None, checks_json: str | None = None,
    ) -> None:
        """Record a terminal state. Fields not passed are left as they are, so a failure after the
        commit keeps its commit sha and model."""
        fields: dict[str, str | None] = {"rsl_state": state.value, "rsl_error": error, "rsl_finished_at": _now()}
        if commit_sha is not None:
            fields["rsl_commit_sha"] = commit_sha
        if model is not None:
            fields["rsl_model"] = model
        if checks_json is not None:
            fields["rsl_checks_json"] = checks_json
        with self._store() as store:
            store.update_resolution(resolution_id, **fields)
            resolution = store.get_resolution(resolution_id)
            issue = store.get_issue(int(resolution["rsl_iss_id"])) if resolution else None
            # An attempt that produced nothing usable hands the issue back; one whose checks ran
            # leaves it in progress until you review and merge it.
            if issue and issue["iss_status"] == IssueStatus.IN_PROGRESS and state in (
                ResolutionState.FAILED, ResolutionState.NO_CHANGES, ResolutionState.CANCELLED,
                ResolutionState.REJECTED,
            ):
                store.set_issue_status(int(issue["iss_id"]), IssueStatus.OPEN)
        if state in CLEANUP_STATES and resolution is not None and issue is not None:
            self._cleanup(
                str(issue["iss_repo"]), state, str(resolution["rsl_branch"]),
                str(resolution["rsl_worktree"]), str(resolution["rsl_base_sha"]),
            )

    # ai: claude-sonnet-5-5 | 2026-12-17
    def _run_agent(self, resolution_id: int, worktree: Path, prompt: str) -> None:
        """Background worker: the outermost boundary, so any failure is recorded, not lost."""
        try:
            with self._store() as store:
                store.update_resolution(resolution_id, rsl_state=ResolutionState.RUNNING.value)
            model = self._stream_agent(resolution_id, worktree, prompt)
            with self._lock:
                cancelled = resolution_id in self._cancelled
                self._cancelled.discard(resolution_id)
            if cancelled:
                self._finish(resolution_id, ResolutionState.CANCELLED, model=model)
                return
            if not run(["git", "status", "--porcelain"], cwd=worktree).stdout.strip():
                self._finish(resolution_id, ResolutionState.NO_CHANGES, model=model)
                return

            with self._store() as store:
                resolution = store.get_resolution(resolution_id)
                issue = store.get_issue(int(resolution["rsl_iss_id"])) if resolution else None
            if issue is None:
                raise ResolveError("The issue for this resolution no longer exists")
            commit_sha = self._commit(worktree, issue, model)
            # Stop here. The checks execute the code the agent just wrote (with the project's .env
            # and network access), so they wait for you to read the diff and approve.
            with self._store() as store:
                store.update_resolution(
                    resolution_id, rsl_state=ResolutionState.AWAITING_APPROVAL.value,
                    rsl_commit_sha=commit_sha, rsl_model=model,
                )
        except Exception as exc:
            log.exception("Resolution %d failed.", resolution_id)
            self._finish(resolution_id, ResolutionState.FAILED, error=f"{type(exc).__name__}: {exc}")

    def _stream_agent(self, resolution_id: int, worktree: Path, prompt: str) -> str:
        """Run the headless agent, appending each stream-json event to the transcript. Returns the model id."""
        cmd = resolve_executable(agent_command(prompt))
        transcript = self._resolutions_dir / str(resolution_id) / "transcript.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        model = ""
        process = subprocess.Popen(
            cmd, cwd=worktree, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        with self._lock:
            self._processes[resolution_id] = process
        timer = threading.Timer(AGENT_TIMEOUT_SECONDS, process.kill)
        timer.start()
        try:
            assert process.stdout is not None
            with transcript.open("a", encoding="utf-8") as sink:
                for line in process.stdout:
                    sink.write(line if line.endswith("\n") else line + "\n")
                    sink.flush()
                    model = model or _model_from_event(line)
            process.wait()
        finally:
            timer.cancel()
            with self._lock:
                self._processes.pop(resolution_id, None)
        return model

    @staticmethod
    def _commit(worktree: Path, issue: sqlite3.Row, model: str) -> str:
        title = str(issue["iss_text"]).strip().splitlines()[0][:TITLE_MAX_CHARS]
        trailer = f"AI-Model: {model}\n" if model else ""
        message = (
            f"Fix: {title}\n\nResolves review issue #{issue['iss_id']} "
            f"({issue['iss_repo']} {issue['iss_file']}:{issue['iss_line']}).\n\n"
            f"Co-Authored-By: Claude <noreply@anthropic.com>\n{trailer}"
        )
        run(["git", "add", "-A"], cwd=worktree)
        run(["git", "commit", "-m", message], cwd=worktree)
        return run(["git", "rev-parse", "HEAD"], cwd=worktree).stdout.strip()


def _model_from_event(line: str) -> str:
    """The model id from a stream-json 'result' event (its modelUsage keys), else ''."""
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return ""
    if isinstance(event, dict) and event.get("type") == "result":
        usage = event.get("modelUsage")
        if isinstance(usage, dict) and usage:
            return str(next(iter(usage)))
    return ""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
