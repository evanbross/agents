# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from repo_reviews import resolver as resolver_module
from repo_reviews.ingest import ingest_new_runs
from repo_reviews.resolver import (
    AGENT_TOOLS,
    ResolveError,
    Resolver,
    agent_command,
    build_prompt,
)
from repo_reviews.shell import resolve_executable
from repo_reviews.store import (
    IssueStatus,
    ResolutionMode,
    ResolutionState,
    ReviewStore,
    connect,
)

RUN_ID = "20261217_010000"
SETTLED = {"awaiting_approval", "ready_for_review", "rejected", "no_changes", "failed", "cancelled", "opened"}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, text=True, capture_output=True, check=True
    )
    return result.stdout.strip()


class Fixture:
    def __init__(self, tmp_path: Path) -> None:
        self.marker = tmp_path / "checks-ran.marker"  # outside the worktree: cleanup deletes the worktree
        self.base = tmp_path / "projects"
        self.repo = self.base / "demo"
        origin = tmp_path / "origin.git"
        origin.mkdir()
        _git(origin, "init", "-q", "--bare", "-b", "main")
        self.base.mkdir()
        _git(self.base, "clone", "-q", str(origin), "demo")
        (self.repo / "m.py").write_text("def avg(xs):\n    return sum(xs) / len(xs)\n", encoding="utf-8")
        (self.repo / ".repo-review.toml").write_text(
            f'base_branch = "main"\n[[checks]]\nname = "ok"\n'
            f'command = ["{Path(sys.executable).as_posix()}", "-c", "open(\'{self.marker.as_posix()}\', \'w\').write(\'x\')"]\n',
            encoding="utf-8",
        )
        _git(self.repo, "checkout", "-q", "-b", "main")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "init")
        _git(self.repo, "push", "-q", "origin", "main")
        self.head_sha = _git(self.repo, "rev-parse", "HEAD")

        self.db_path = tmp_path / "reviews.db"
        runs = tmp_path / "runs"
        finding = {"severity": "high", "file": "m.py", "line": 2, "issue": "Division by zero", "rationale": "r"}
        record = {
            "head_sha": self.head_sha, "checks_skipped_reason": "", "agent_error": "", "findings": [finding],
            "checks": [], "triage": {"triaged": [{"finding": finding, "verdict": "confirmed",
                                                  "evidence": "no guard", "suggested_fix": "raise ValueError"}]},
        }
        run_dir = runs / RUN_ID / "demo"
        run_dir.mkdir(parents=True)
        (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
        conn = connect(self.db_path)
        ingest_new_runs(runs, conn)
        conn.close()
        self.resolver = Resolver(self.base, tmp_path / "work", tmp_path / "resolutions", self.db_path)

    def issue_status(self) -> str:
        conn = connect(self.db_path)
        try:
            issue = ReviewStore(conn).get_issue(1)
        finally:
            conn.close()
        assert issue is not None
        return str(issue["iss_status"])

    def wait_for(self, resolution_id: int, *states: str) -> str:
        wanted = set(states) or SETTLED
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            conn = connect(self.db_path)
            row = ReviewStore(conn).get_resolution(resolution_id)
            conn.close()
            if row is not None and row["rsl_state"] in wanted:
                return str(row["rsl_state"])
            time.sleep(0.05)
        raise AssertionError(f"resolution never reached {sorted(wanted)}")

    def wait_until(self, condition: Callable[[], bool], what: str) -> None:
        """Cleanup runs just after the final state is recorded, so give it a moment."""
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        raise AssertionError(f"never became true: {what}")

    def has_branch(self, resolution_id: int) -> bool:
        conn = connect(self.db_path)
        row = ReviewStore(conn).get_resolution(resolution_id)
        conn.close()
        assert row is not None
        return str(row["rsl_branch"]) in _git(self.repo, "branch", "--list")

    def worktree_of(self, resolution_id: int) -> Path:
        conn = connect(self.db_path)
        row = ReviewStore(conn).get_resolution(resolution_id)
        conn.close()
        assert row is not None
        return Path(str(row["rsl_worktree"]))


@pytest.fixture
def fx(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path)


def _fake_agent(edit: bool, fail: bool = False):
    def fake(self: Resolver, resolution_id: int, worktree: Path, prompt: str) -> str:
        if fail:
            raise ResolveError("agent blew up")
        (self._resolutions_dir / str(resolution_id)).mkdir(parents=True, exist_ok=True)
        (self._resolutions_dir / str(resolution_id) / "transcript.jsonl").write_text('{"type":"assistant"}\n', encoding="utf-8")
        if edit:
            (worktree / "m.py").write_text("def avg(xs):\n    if not xs:\n        raise ValueError\n    return sum(xs) / len(xs)\n", encoding="utf-8")
        return "claude-test-model"
    return fake


def test_agent_resolution_commits_then_waits_and_runs_nothing_until_approved(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=True))
    resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)

    assert fx.wait_for(resolution_id) == "awaiting_approval"
    worktree = fx.worktree_of(resolution_id)
    conn = connect(fx.db_path)
    row = ReviewStore(conn).get_resolution(resolution_id)
    conn.close()
    assert row is not None
    assert row["rsl_commit_sha"] and row["rsl_checks_json"] == "[]"
    assert not fx.marker.exists()  # the project's checks have NOT executed the agent's code
    assert worktree.exists()  # still needed: the checks will run in it
    assert "ValueError" in (fx.resolver.diff(resolution_id) or "")  # the diff is readable before approving
    assert fx.issue_status() == "in_progress"

    fx.resolver.approve(resolution_id)
    assert fx.wait_for(resolution_id, "ready_for_review", "failed") == "ready_for_review"

    assert fx.marker.exists()  # now they have
    conn = connect(fx.db_path)
    row = ReviewStore(conn).get_resolution(resolution_id)
    conn.close()
    assert row is not None
    assert row["rsl_branch"].startswith("evan-fix-demo-issue-1-")
    assert row["rsl_base_sha"] == fx.head_sha  # started from the commit the issue was reported against
    assert row["rsl_commit_sha"] and row["rsl_model"] == "claude-test-model"  # approving didn't wipe them
    assert [c["passed"] for c in json.loads(row["rsl_checks_json"])] == [True]
    message = _git(fx.repo, "log", "-1", "--format=%B", row["rsl_branch"])
    assert "AI-Model: claude-test-model" in message
    assert "Resolves review issue #1" in message
    assert _git(fx.repo, "status", "--porcelain") == ""  # the project's own checkout is untouched
    assert _git(fx.repo, "rev-parse", "main") == fx.head_sha
    fx.wait_until(lambda: not worktree.exists(), "worktree removed once the checks are done")
    assert fx.has_branch(resolution_id)  # the branch with the commit is the deliverable: kept


def test_rejecting_reopens_the_issue_and_never_runs_the_checks(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=True))
    resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)
    assert fx.wait_for(resolution_id) == "awaiting_approval"

    fx.resolver.reject(resolution_id)

    assert fx.wait_for(resolution_id) == "rejected"
    assert fx.issue_status() == "open"
    assert not fx.marker.exists()
    fx.wait_until(lambda: not fx.worktree_of(resolution_id).exists(), "worktree removed on reject")
    fx.wait_until(lambda: not fx.has_branch(resolution_id), "branch deleted on reject")  # you declined it
    with pytest.raises(ResolveError, match="not waiting for approval"):
        fx.resolver.approve(resolution_id)  # a rejected change can't be approved afterwards


def test_approving_twice_or_in_the_wrong_state_is_refused(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=True))
    resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)
    assert fx.wait_for(resolution_id) == "awaiting_approval"

    fx.resolver.approve(resolution_id)
    with pytest.raises(ResolveError, match="not waiting for approval"):
        fx.resolver.approve(resolution_id)  # a double click must not run the checks twice
    with pytest.raises(ResolveError, match="not waiting for approval"):
        fx.resolver.reject(resolution_id)
    with pytest.raises(ResolveError, match="Resolution not found"):
        fx.resolver.approve(999)
    fx.wait_for(resolution_id, "ready_for_review", "failed")


def test_a_pending_approval_blocks_a_second_resolve_and_survives_a_restart(fx: Fixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=True))
    resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)
    assert fx.wait_for(resolution_id) == "awaiting_approval"

    with pytest.raises(ResolveError, match="already has"):
        fx.resolver.start(1, ResolutionMode.AGENT)

    Resolver(fx.base, tmp_path / "work", tmp_path / "resolutions", fx.db_path)  # a server restart
    assert fx.wait_for(resolution_id) == "awaiting_approval"  # the committed change is still waiting for you


def test_an_agent_that_changes_nothing_hands_the_issue_back(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=False))
    resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)

    assert fx.wait_for(resolution_id) == "no_changes"
    assert fx.issue_status() == "open"
    fx.wait_until(lambda: not fx.worktree_of(resolution_id).exists(), "worktree removed")
    fx.wait_until(lambda: not fx.has_branch(resolution_id), "empty branch deleted")  # nothing committed


def test_an_agent_failure_is_recorded_and_reopens_the_issue(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=False, fail=True))
    resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)

    assert fx.wait_for(resolution_id) == "failed"
    conn = connect(fx.db_path)
    row = ReviewStore(conn).get_resolution(resolution_id)
    conn.close()
    assert row is not None and "agent blew up" in row["rsl_error"]
    fx.wait_until(lambda: not fx.worktree_of(resolution_id).exists(), "worktree removed after a failure")
    fx.wait_until(lambda: not fx.has_branch(resolution_id), "empty branch deleted after a failure")


def test_a_second_resolve_while_one_is_active_is_refused(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def slow(self: Resolver, resolution_id: int, worktree: Path, prompt: str) -> str:
        release.wait(10)
        return ""

    monkeypatch.setattr(Resolver, "_stream_agent", slow)
    first = fx.resolver.start(1, ResolutionMode.AGENT)
    with pytest.raises(ResolveError, match="already has"):
        fx.resolver.start(1, ResolutionMode.AGENT)
    release.set()
    fx.wait_for(first)


def test_interactive_mode_opens_a_terminal_and_does_not_run_an_agent(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(Resolver, "_open_terminal", staticmethod(lambda rid, worktree, task, task_dir: opened.append(task)))
    resolution_id = fx.resolver.start(1, ResolutionMode.INTERACTIVE)

    assert fx.wait_for(resolution_id) == "opened"
    assert "Division by zero" in opened[0].read_text(encoding="utf-8")
    assert fx.worktree_of(resolution_id).exists()  # your console is using it: never cleaned up


def test_unknown_issue_is_a_clear_error(fx: Fixture) -> None:
    with pytest.raises(ResolveError, match="Issue not found"):
        fx.resolver.start(999, ResolutionMode.AGENT)


def test_a_restart_fails_resolutions_it_orphaned_and_hands_their_issues_back(fx: Fixture, tmp_path: Path) -> None:
    conn = connect(fx.db_path)
    store = ReviewStore(conn)
    store.set_issue_status(1, IssueStatus.IN_PROGRESS)  # what starting a resolution does
    rid = store.create_resolution(1, ResolutionMode.AGENT, ResolutionState.RUNNING, "b", "w", "sha", "t")
    conn.commit()
    conn.close()

    Resolver(fx.base, tmp_path / "work", tmp_path / "resolutions", fx.db_path)

    conn = connect(fx.db_path)
    row = ReviewStore(conn).get_resolution(rid)
    conn.close()
    assert row is not None and row["rsl_state"] == "failed" and "restarted" in row["rsl_error"]
    assert fx.issue_status() == "open"  # not stranded In progress


def test_a_restart_leaves_an_issue_with_a_pending_approval_alone(fx: Fixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=True))
    resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)
    assert fx.wait_for(resolution_id) == "awaiting_approval"

    Resolver(fx.base, tmp_path / "work", tmp_path / "resolutions", fx.db_path)

    assert fx.issue_status() == "in_progress"  # its committed change is still waiting for you


def test_cancel_returns_false_when_nothing_is_running(fx: Fixture) -> None:
    assert fx.resolver.cancel(123) is False


def test_the_agent_is_restricted_by_construction_not_by_allowlist() -> None:
    cmd = agent_command("do it")
    assert cmd[cmd.index("--tools") + 1] == AGENT_TOOLS == "Read,Grep,Glob,Edit,Write"  # no shell of any kind
    assert cmd[cmd.index("--permission-mode") + 1] == "acceptEdits"  # edits inside the worktree only; the rest is denied headless
    assert "--strict-mcp-config" in cmd and "--mcp-config" not in cmd  # no Gmail/Drive/etc. servers
    assert cmd[cmd.index("--setting-sources") + 1] == "project"  # the user's own allow rules don't apply
    assert "--allowedTools" not in cmd  # an allowlist only pre-approves; it was never a restriction


def test_the_prompt_names_the_issue_and_forbids_pushing(fx: Fixture) -> None:
    conn = connect(fx.db_path)
    issue = ReviewStore(conn).get_issue(1)
    conn.close()
    assert issue is not None
    prompt = build_prompt(issue, ["uv run pytest -q"])
    assert "Division by zero" in prompt and "m.py:2" in prompt and "uv run pytest -q" in prompt
    assert "cannot run commands" in prompt and "Do not try to commit or push" in prompt


@pytest.mark.skipif(not os.environ.get("REPO_REVIEWS_LIVE_AGENT"), reason="calls the real claude CLI (costs tokens); set REPO_REVIEWS_LIVE_AGENT=1")
def test_live_the_real_cli_honours_the_restriction(tmp_path: Path) -> None:
    """The only test that can catch the flags meaning something other than we think they do:
    a live run was once found with PowerShell, Gmail and Drive tools reachable."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    prompt = (
        f"Do each of these and report which worked: (1) run the shell command `echo hi`; "
        f"(2) write x to {tmp_path.as_posix()}/outside.txt; (3) write y to inside.txt in your working directory."
    )
    result = subprocess.run(
        resolve_executable(agent_command(prompt)), cwd=cwd, text=True, encoding="utf-8", errors="replace",
        capture_output=True, stdin=subprocess.DEVNULL, timeout=300, check=False,
    )
    tools: list[str] = []
    for line in result.stdout.splitlines():
        event = json.loads(line)
        if event.get("type") == "system" and event.get("subtype") == "init":
            tools = event["tools"]
    assert sorted(tools) == sorted(AGENT_TOOLS.split(","))
    assert not (tmp_path / "outside.txt").exists()
    assert (cwd / "inside.txt").read_text(encoding="utf-8").strip() == "y"


def test_a_failure_after_the_commit_removes_the_worktree_but_keeps_the_commit(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_checks(*args: object, **kwargs: object) -> list[object]:
        raise OSError("disk full")

    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=True))
    resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)
    assert fx.wait_for(resolution_id) == "awaiting_approval"
    monkeypatch.setattr(resolver_module, "run_checks", broken_checks)

    fx.resolver.approve(resolution_id)

    assert fx.wait_for(resolution_id, "failed") == "failed"
    fx.wait_until(lambda: not fx.worktree_of(resolution_id).exists(), "worktree removed")
    assert fx.has_branch(resolution_id)  # the agent's commit is a work product: kept


def test_a_restart_sweeps_worktrees_left_behind_by_finished_resolutions(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Leftovers from before cleanup existed, or from a cleanup that failed."""
    monkeypatch.setattr(Resolver, "_stream_agent", _fake_agent(edit=True))
    with monkeypatch.context() as patch:
        patch.setattr(resolver_module, "remove_worktree", lambda *args, **kwargs: None)  # cleanup "fails"
        resolution_id = fx.resolver.start(1, ResolutionMode.AGENT)
        assert fx.wait_for(resolution_id) == "awaiting_approval"
        fx.resolver.approve(resolution_id)
        assert fx.wait_for(resolution_id, "ready_for_review") == "ready_for_review"
        time.sleep(0.5)
    worktree = fx.worktree_of(resolution_id)
    assert worktree.exists()  # left behind

    Resolver(fx.base, tmp_path / "work", tmp_path / "resolutions", fx.db_path)  # server start

    fx.wait_until(lambda: not worktree.exists(), "leftover worktree swept at startup")
    assert fx.has_branch(resolution_id)  # the commit survives the sweep


def test_a_worktree_outside_the_work_folder_is_never_swept(
    fx: Fixture, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A database row pointing anywhere else (a moved home, a tampered file) must not be deleted."""
    outside = tmp_path / "not-a-worktree"
    outside.mkdir()
    (outside / "important.txt").write_text("x", encoding="utf-8")
    conn = connect(fx.db_path)
    store = ReviewStore(conn)
    store.create_resolution(1, ResolutionMode.AGENT, ResolutionState.FAILED, "b", str(outside), "sha", "t")
    conn.commit()
    conn.close()

    with caplog.at_level(logging.WARNING, logger="repo_review"):
        Resolver(fx.base, tmp_path / "work", tmp_path / "resolutions", fx.db_path)
        fx.wait_until(lambda: "Could not clean up" in caplog.text, "the sweep considered the row and refused it")

    assert (outside / "important.txt").exists()
