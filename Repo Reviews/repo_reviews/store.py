# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""SQLite index of review runs and issues, the GUI's single query surface.

The per-run files under runs/ stay the raw record; this database is rebuilt from them
by ingest.py, except for the one thing only it owns: each issue's status.

Column prefixes: runs run_, repo_runs rrn_, checks chk_, issues iss_, resolutions rsl_.
Repository methods never commit; the caller owns the transaction.
"""

import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS repo_runs (
    rrn_id INTEGER PRIMARY KEY AUTOINCREMENT,
    rrn_run_id TEXT NOT NULL REFERENCES runs (run_id),
    rrn_repo TEXT NOT NULL,
    rrn_head_sha TEXT NOT NULL,
    rrn_skipped_reason TEXT NOT NULL,
    rrn_agent_error TEXT NOT NULL,
    rrn_summary_md TEXT NOT NULL,
    UNIQUE (rrn_run_id, rrn_repo)
);
CREATE TABLE IF NOT EXISTS checks (
    chk_id INTEGER PRIMARY KEY AUTOINCREMENT,
    chk_rrn_id INTEGER NOT NULL REFERENCES repo_runs (rrn_id),
    chk_name TEXT NOT NULL,
    chk_exit_code INTEGER,
    chk_duration_seconds REAL NOT NULL,
    chk_output_file TEXT NOT NULL,
    chk_note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS issues (
    iss_id INTEGER PRIMARY KEY AUTOINCREMENT,
    iss_repo TEXT NOT NULL,
    iss_fingerprint TEXT NOT NULL,
    iss_severity TEXT NOT NULL,
    iss_file TEXT NOT NULL,
    iss_line INTEGER NOT NULL,
    iss_text TEXT NOT NULL,
    iss_rationale TEXT NOT NULL,
    iss_verdict TEXT,
    iss_evidence TEXT NOT NULL,
    iss_suggested_fix TEXT NOT NULL,
    iss_status TEXT NOT NULL,
    iss_first_run_id TEXT NOT NULL REFERENCES runs (run_id),
    iss_last_run_id TEXT NOT NULL REFERENCES runs (run_id),
    UNIQUE (iss_repo, iss_fingerprint)
);
CREATE TABLE IF NOT EXISTS resolutions (
    rsl_id INTEGER PRIMARY KEY AUTOINCREMENT,
    rsl_iss_id INTEGER NOT NULL REFERENCES issues (iss_id),
    rsl_mode TEXT NOT NULL,
    rsl_state TEXT NOT NULL,
    rsl_branch TEXT NOT NULL,
    rsl_worktree TEXT NOT NULL,
    rsl_base_sha TEXT NOT NULL,
    rsl_commit_sha TEXT,
    rsl_model TEXT NOT NULL DEFAULT '',
    rsl_error TEXT NOT NULL DEFAULT '',
    rsl_checks_json TEXT NOT NULL DEFAULT '[]',
    rsl_started_at TEXT NOT NULL,
    rsl_finished_at TEXT
);
-- One live resolution per issue: a second concurrent Resolve click fails this index instead of
-- racing a check-then-insert. awaiting_approval counts as live: its worktree and branch are
-- still in use, and a second attempt would leave the first one stranded. A database made before
-- awaiting_approval existed has the narrower index; _migrate() replaces it, once.
CREATE UNIQUE INDEX IF NOT EXISTS resolutions_one_active_per_issue
    ON resolutions (rsl_iss_id) WHERE rsl_state IN ('queued', 'running', 'checking', 'awaiting_approval');
"""


class IssueStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    FIXED = "fixed"
    DISMISSED = "dismissed"


class ResolutionMode(StrEnum):
    AGENT = "agent"  # headless fix agent, then the configured checks
    INTERACTIVE = "interactive"  # a Claude Code session opened in the worktree for you


class ResolutionState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CHECKING = "checking"
    AWAITING_APPROVAL = "awaiting_approval"  # committed on its branch; nothing has been run yet
    REJECTED = "rejected"  # you declined it at the approval step
    READY_FOR_REVIEW = "ready_for_review"  # approved, checks ran and are recorded
    NO_CHANGES = "no_changes"
    FAILED = "failed"
    CANCELLED = "cancelled"
    OPENED = "opened"  # interactive mode: the session was launched; the rest is up to you


class ResolutionActiveError(Exception):
    """The issue already has a queued/running/checking/awaiting-approval resolution."""


@dataclass(frozen=True)
class IssueUpsert:
    """One finding as seen in one run, ready to merge into the issues table."""

    repo: str
    fingerprint: str
    severity: str
    file: str
    line: int
    text: str
    rationale: str
    verdict: str | None
    evidence: str
    suggested_fix: str
    run_id: str


@dataclass(frozen=True)
class CheckRow:
    name: str
    exit_code: int | None
    duration_seconds: float
    output_file: str
    note: str


# ai: claude-sonnet-5-5 | 2026-12-18
def _migrate(conn: sqlite3.Connection) -> None:
    """Replace the first version's narrower one-live-resolution index, only when it is that one.
    Never drop-and-recreate unconditionally: every request opens a connection, two at once would
    race ("index already exists"), and each would briefly leave the table without the guarantee."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'resolutions_one_active_per_issue'").fetchone()
    if row is not None and "awaiting_approval" not in row["sql"]:
        conn.execute("DROP INDEX IF EXISTS resolutions_one_active_per_issue")  # IF EXISTS: a racing connection may have


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _migrate(conn)
    conn.executescript(SCHEMA)
    return conn


class ReviewStore:
    """All SQL for the review index. The connection is injected so tests can use :memory:."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def has_repo_run(self, run_id: str, repo: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM repo_runs WHERE rrn_run_id = ? AND rrn_repo = ?", (run_id, repo)
        ).fetchone()
        return row is not None

    def add_repo_run(
        self, run_id: str, repo: str, head_sha: str, skipped_reason: str, agent_error: str,
        summary_md: str, checks: list[CheckRow],
    ) -> int:
        self._conn.execute("INSERT OR IGNORE INTO runs (run_id) VALUES (?)", (run_id,))
        cursor = self._conn.execute(
            "INSERT INTO repo_runs (rrn_run_id, rrn_repo, rrn_head_sha, rrn_skipped_reason,"
            " rrn_agent_error, rrn_summary_md) VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, repo, head_sha, skipped_reason, agent_error, summary_md),
        )
        repo_run_id = cursor.lastrowid
        assert repo_run_id is not None  # an INSERT always yields a rowid
        self._conn.executemany(
            "INSERT INTO checks (chk_rrn_id, chk_name, chk_exit_code, chk_duration_seconds,"
            " chk_output_file, chk_note) VALUES (?, ?, ?, ?, ?, ?)",
            [(repo_run_id, c.name, c.exit_code, c.duration_seconds, c.output_file, c.note) for c in checks],
        )
        return repo_run_id

    def upsert_issue(self, issue: IssueUpsert) -> None:
        """Insert a new issue, or refresh an existing one. A `fixed` issue that shows up again
        is a regression and reopens; a `dismissed` or `in_progress` one keeps the user's status."""
        initial_status = IssueStatus.DISMISSED if issue.verdict == "false_positive" else IssueStatus.OPEN
        self._conn.execute(
            """
            INSERT INTO issues (iss_repo, iss_fingerprint, iss_severity, iss_file, iss_line, iss_text,
                iss_rationale, iss_verdict, iss_evidence, iss_suggested_fix, iss_status,
                iss_first_run_id, iss_last_run_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (iss_repo, iss_fingerprint) DO UPDATE SET
                iss_severity = excluded.iss_severity,
                iss_line = excluded.iss_line,
                iss_rationale = excluded.iss_rationale,
                iss_verdict = excluded.iss_verdict,
                iss_evidence = excluded.iss_evidence,
                iss_suggested_fix = excluded.iss_suggested_fix,
                iss_last_run_id = excluded.iss_last_run_id,
                iss_status = CASE WHEN iss_status = 'fixed' THEN 'open' ELSE iss_status END
            """,
            (issue.repo, issue.fingerprint, issue.severity, issue.file, issue.line, issue.text,
             issue.rationale, issue.verdict, issue.evidence, issue.suggested_fix, initial_status.value,
             issue.run_id, issue.run_id),
        )

    def set_issue_status(self, issue_id: int, status: IssueStatus) -> bool:
        cursor = self._conn.execute("UPDATE issues SET iss_status = ? WHERE iss_id = ?", (status.value, issue_id))
        return cursor.rowcount == 1

    def get_issue(self, issue_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM issues WHERE iss_id = ?", (issue_id,)).fetchone()

    def issue_head_sha(self, issue_id: int) -> str | None:
        """The commit the issue was last reported against, so the fix starts from the code
        the line numbers and evidence describe."""
        row = self._conn.execute(
            "SELECT rr.rrn_head_sha FROM issues i JOIN repo_runs rr"
            " ON rr.rrn_run_id = i.iss_last_run_id AND rr.rrn_repo = i.iss_repo WHERE i.iss_id = ?",
            (issue_id,),
        ).fetchone()
        return str(row["rrn_head_sha"]) if row else None

    def create_resolution(
        self, issue_id: int, mode: ResolutionMode, state: ResolutionState, branch: str, worktree: str,
        base_sha: str, started_at: str,
    ) -> int:
        try:
            cursor = self._conn.execute(
                "INSERT INTO resolutions (rsl_iss_id, rsl_mode, rsl_state, rsl_branch, rsl_worktree,"
                " rsl_base_sha, rsl_started_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (issue_id, mode.value, state.value, branch, worktree, base_sha, started_at),
            )
        except sqlite3.IntegrityError as exc:
            raise ResolutionActiveError(f"Issue {issue_id} already has an active resolution") from exc
        resolution_id = cursor.lastrowid
        assert resolution_id is not None  # an INSERT always yields a rowid
        return resolution_id

    _UPDATABLE_RESOLUTION_COLUMNS = frozenset(
        {"rsl_state", "rsl_commit_sha", "rsl_model", "rsl_error", "rsl_checks_json", "rsl_finished_at"}
    )

    def update_resolution(self, resolution_id: int, **fields: str | None) -> None:
        unknown = fields.keys() - self._UPDATABLE_RESOLUTION_COLUMNS
        if unknown:
            raise ValueError(f"Unknown resolution columns: {sorted(unknown)}")
        assignments = ", ".join(f"{column} = ?" for column in fields)
        self._conn.execute(
            f"UPDATE resolutions SET {assignments} WHERE rsl_id = ?",
            (*fields.values(), resolution_id),
        )

    def transition_resolution(self, resolution_id: int, from_state: ResolutionState, to_state: ResolutionState) -> bool:
        """Move a resolution between states only if it is still in from_state: one atomic UPDATE,
        so two clicks (approve twice, approve and reject) can't both win."""
        cursor = self._conn.execute(
            "UPDATE resolutions SET rsl_state = ? WHERE rsl_id = ? AND rsl_state = ?",
            (to_state.value, resolution_id, from_state.value),
        )
        return cursor.rowcount == 1

    def get_resolution(self, resolution_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM resolutions WHERE rsl_id = ?", (resolution_id,)).fetchone()

    def list_resolutions(self, issue_id: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM resolutions WHERE rsl_iss_id = ? ORDER BY rsl_id DESC", (issue_id,)
        ).fetchall()

    def fail_stale_resolutions(self, finished_at: str) -> int:
        """At server start nothing can still be running: fail whatever a restart orphaned, and hand
        each one's issue back (the same as any other failed attempt), so it isn't left In progress
        with nothing behind it."""
        live = "('queued', 'running', 'checking')"
        # First, while the orphaned resolutions can still be identified by their state.
        self._conn.execute(
            "UPDATE issues SET iss_status = 'open' WHERE iss_status = 'in_progress' AND iss_id IN"
            f" (SELECT rsl_iss_id FROM resolutions WHERE rsl_state IN {live})"
        )
        cursor = self._conn.execute(
            "UPDATE resolutions SET rsl_state = 'failed', rsl_error = 'The server restarted while this was running',"
            f" rsl_finished_at = ? WHERE rsl_state IN {live}",
            (finished_at,),
        )
        return cursor.rowcount

    def list_settled_resolutions(self) -> list[sqlite3.Row]:
        """Resolutions that no longer need their worktree (not queued/running/checking, not waiting for
        approval, not an interactive session), with the repo name needed to find the repository."""
        return self._conn.execute(
            "SELECT r.rsl_id, r.rsl_state, r.rsl_branch, r.rsl_worktree, r.rsl_base_sha, i.iss_repo"
            " FROM resolutions r JOIN issues i ON i.iss_id = r.rsl_iss_id"
            " WHERE r.rsl_state IN ('ready_for_review', 'failed', 'cancelled', 'no_changes', 'rejected')"
        ).fetchall()

    def list_runs(self) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT r.run_id,
                   COUNT(DISTINCT rr.rrn_id) AS run_repo_count,
                   COALESCE(SUM(c.chk_id IS NOT NULL AND c.chk_exit_code IS NOT 0), 0) AS run_failed_check_count
            FROM runs r
            LEFT JOIN repo_runs rr ON rr.rrn_run_id = r.run_id
            LEFT JOIN checks c ON c.chk_rrn_id = rr.rrn_id
            GROUP BY r.run_id ORDER BY r.run_id DESC
            """
        ).fetchall()

    def list_repo_runs(self, run_id: str) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM repo_runs WHERE rrn_run_id = ? ORDER BY rrn_repo", (run_id,)
        ).fetchall()

    def list_checks(self, repo_run_id: int) -> list[sqlite3.Row]:
        return self._conn.execute("SELECT * FROM checks WHERE chk_rrn_id = ? ORDER BY chk_id", (repo_run_id,)).fetchall()

    def get_check(self, check_id: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT c.*, rr.rrn_run_id, rr.rrn_repo FROM checks c JOIN repo_runs rr ON rr.rrn_id = c.chk_rrn_id"
            " WHERE c.chk_id = ?", (check_id,),
        ).fetchone()

    def list_issues(self, repo: str | None, status: IssueStatus | None) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM issues WHERE (? IS NULL OR iss_repo = ?) AND (? IS NULL OR iss_status = ?)"
            " ORDER BY CASE iss_severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, iss_id",
            (repo, repo, status.value if status else None, status.value if status else None),
        ).fetchall()
