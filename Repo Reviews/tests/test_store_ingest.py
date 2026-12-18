# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
import json
import sqlite3
import threading
from pathlib import Path

import pytest

from repo_reviews.ingest import fingerprint, ingest_new_runs
from repo_reviews.store import IssueStatus, ReviewStore, connect


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    return connect(tmp_path / "reviews.db")


def _write_run(
    runs_dir: Path, run_id: str, repo: str = "demo", issue: str = "Division by zero",
    verdict: str = "confirmed", checks: list[dict[str, object]] | None = None,
) -> None:
    finding = {"severity": "high", "file": "m.py", "line": 2, "issue": issue, "rationale": "r"}
    record = {
        "head_sha": "abc12345", "checks_skipped_reason": "", "agent_error": "", "findings": [finding],
        "checks": checks if checks is not None else [],
        "triage": {"triaged": [{"finding": finding, "verdict": verdict, "evidence": "e", "suggested_fix": "f"}]},
    }
    repo_dir = runs_dir / run_id / repo
    repo_dir.mkdir(parents=True)
    (repo_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    (repo_dir / "SUMMARY.md").write_text("# summary", encoding="utf-8")


def test_ingest_is_idempotent(tmp_path: Path, conn: sqlite3.Connection) -> None:
    _write_run(tmp_path / "runs", "20261217_010000")
    assert ingest_new_runs(tmp_path / "runs", conn) == 1
    assert ingest_new_runs(tmp_path / "runs", conn) == 0
    assert len(ReviewStore(conn).list_issues(None, None)) == 1


def test_same_issue_next_night_is_one_issue_with_a_new_last_run(tmp_path: Path, conn: sqlite3.Connection) -> None:
    _write_run(tmp_path / "runs", "20261217_010000")
    _write_run(tmp_path / "runs", "20261218_010000", issue="  division BY zero ")
    ingest_new_runs(tmp_path / "runs", conn)
    [issue] = ReviewStore(conn).list_issues(None, None)
    assert issue["iss_first_run_id"] == "20261217_010000"
    assert issue["iss_last_run_id"] == "20261218_010000"


def test_dismissed_stays_dismissed_but_fixed_reopens(tmp_path: Path, conn: sqlite3.Connection) -> None:
    store = ReviewStore(conn)
    _write_run(tmp_path / "runs", "20261217_010000")
    ingest_new_runs(tmp_path / "runs", conn)
    issue_id = store.list_issues(None, None)[0]["iss_id"]

    store.set_issue_status(issue_id, IssueStatus.DISMISSED)
    _write_run(tmp_path / "runs", "20261218_010000")
    ingest_new_runs(tmp_path / "runs", conn)
    assert store.list_issues(None, None)[0]["iss_status"] == "dismissed"

    store.set_issue_status(issue_id, IssueStatus.FIXED)
    _write_run(tmp_path / "runs", "20261219_010000")
    ingest_new_runs(tmp_path / "runs", conn)
    assert store.list_issues(None, None)[0]["iss_status"] == "open"


def test_false_positive_starts_dismissed(tmp_path: Path, conn: sqlite3.Connection) -> None:
    _write_run(tmp_path / "runs", "20261217_010000", verdict="false_positive")
    ingest_new_runs(tmp_path / "runs", conn)
    assert ReviewStore(conn).list_issues(None, IssueStatus.DISMISSED)[0]["iss_verdict"] == "false_positive"


def test_malformed_run_is_skipped_not_fatal(tmp_path: Path, conn: sqlite3.Connection) -> None:
    runs = tmp_path / "runs"
    _write_run(runs, "20261217_010000", repo="good")
    (runs / "20261217_010000" / "bad").mkdir()
    (runs / "20261217_010000" / "bad" / "run.json").write_text("{}", encoding="utf-8")
    assert ingest_new_runs(runs, conn) == 1


def test_run_with_no_checks_counts_zero_failures(tmp_path: Path, conn: sqlite3.Connection) -> None:
    runs = tmp_path / "runs"
    _write_run(runs, "20261217_010000")
    _write_run(
        runs, "20261218_010000",
        checks=[{"name": "pytest", "exit_code": 1, "duration_seconds": 1.0, "output_file": "pytest.txt"},
                {"name": "ruff", "exit_code": None, "duration_seconds": 0.0, "output_file": "ruff.txt"},
                {"name": "ok", "exit_code": 0, "duration_seconds": 1.0, "output_file": "ok.txt"}],
    )
    ingest_new_runs(runs, conn)
    counts = {row["run_id"]: row["run_failed_check_count"] for row in ReviewStore(conn).list_runs()}
    assert counts == {"20261217_010000": 0, "20261218_010000": 2}


def test_fingerprint_ignores_case_and_whitespace_but_not_file() -> None:
    assert fingerprint("a.py", "Bad  thing") == fingerprint("a.py", " bad thing ")
    assert fingerprint("a.py", "bad thing") != fingerprint("b.py", "bad thing")


def test_a_database_made_by_the_first_version_gets_the_wider_active_index(tmp_path: Path) -> None:
    """The first version's unique index covered queued/running/checking only. IF NOT EXISTS would
    have kept it, silently letting a second Resolve start while one awaited approval."""
    db_path = tmp_path / "old.db"
    old = sqlite3.connect(db_path)
    old.executescript(
        "CREATE TABLE resolutions (rsl_id INTEGER PRIMARY KEY, rsl_iss_id INTEGER, rsl_state TEXT);"
        "CREATE UNIQUE INDEX resolutions_one_active_per_issue ON resolutions (rsl_iss_id)"
        " WHERE rsl_state IN ('queued', 'running', 'checking');"
    )
    old.close()

    conn = connect(db_path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'resolutions_one_active_per_issue'").fetchone()[0]
    conn.close()
    assert "awaiting_approval" in sql


def test_opening_many_connections_at_once_never_races_the_index_migration(tmp_path: Path) -> None:
    """Every request opens a connection. The first version of the migration dropped and recreated
    the index each time, so two at once failed with 'index already exists'."""
    db_path = tmp_path / "old.db"
    old = sqlite3.connect(db_path)
    old.executescript(
        "CREATE TABLE resolutions (rsl_id INTEGER PRIMARY KEY, rsl_iss_id INTEGER, rsl_state TEXT);"
        "CREATE UNIQUE INDEX resolutions_one_active_per_issue ON resolutions (rsl_iss_id)"
        " WHERE rsl_state IN ('queued', 'running', 'checking');"
    )
    old.close()
    errors: list[BaseException] = []

    def open_and_close() -> None:
        try:
            connect(db_path).close()
        except sqlite3.Error as exc:
            errors.append(exc)

    threads = [threading.Thread(target=open_and_close) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
