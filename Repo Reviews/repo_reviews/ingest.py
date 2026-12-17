# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Load runs/<run_id>/<repo>/run.json into the store. Idempotent: already-loaded runs are skipped."""

import hashlib
import json
import logging
import re
import sqlite3
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from repo_reviews.models import Finding, TriagedFinding
from repo_reviews.store import CheckRow, IssueUpsert, ReviewStore

log = logging.getLogger("repo_review")

FINGERPRINT_TEXT_CHARS = 200


class _CheckRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")  # run.json also carries command and passed

    name: str
    exit_code: int | None
    duration_seconds: float
    output_file: str
    note: str = ""


class _TriageRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    triaged: list[TriagedFinding]


class RunRecord(BaseModel):
    """The shape pipeline.py writes to run.json."""

    model_config = ConfigDict(extra="forbid")

    head_sha: str
    checks: list[_CheckRecord]
    checks_skipped_reason: str
    findings: list[Finding]
    triage: _TriageRecord | None
    agent_error: str


# ai: claude-sonnet-5-5 | 2026-12-17
def fingerprint(file: str, issue_text: str) -> str:
    """Stable identity for 'the same issue next night'. The line number is left out because
    it shifts with every edit; the wording is normalised but still model-generated, so a
    finding the critic rephrases substantially will register as a new issue."""
    normalized = re.sub(r"\s+", " ", issue_text.lower()).strip()[:FINGERPRINT_TEXT_CHARS]
    return hashlib.sha1(f"{file}|{normalized}".encode()).hexdigest()


# ai: claude-sonnet-5-5 | 2026-12-17
def ingest_new_runs(runs_dir: Path, conn: sqlite3.Connection) -> int:
    """Load every not-yet-seen repo run under *runs_dir*; return how many were added."""
    store = ReviewStore(conn)
    added = 0
    for run_dir in sorted(path for path in runs_dir.glob("*") if path.is_dir()):
        for repo_dir in sorted(path for path in run_dir.glob("*") if (path / "run.json").is_file()):
            if store.has_repo_run(run_dir.name, repo_dir.name):
                continue
            try:
                record = RunRecord.model_validate_json((repo_dir / "run.json").read_text(encoding="utf-8"))
            except ValidationError as exc:
                log.error("Skipping %s: run.json does not match the expected shape: %s", repo_dir, exc)
                continue
            summary_file = repo_dir / "SUMMARY.md"
            summary = summary_file.read_text(encoding="utf-8") if summary_file.exists() else ""
            _add_record(store, run_dir.name, repo_dir.name, record, summary)
            conn.commit()  # one repo run per transaction: a bad one never blocks the others
            added += 1
    return added


def _add_record(store: ReviewStore, run_id: str, repo: str, record: RunRecord, summary: str) -> None:
    store.add_repo_run(
        run_id, repo, record.head_sha, record.checks_skipped_reason, record.agent_error, summary,
        [CheckRow(c.name, c.exit_code, c.duration_seconds, c.output_file, c.note) for c in record.checks],
    )
    if record.triage is not None:
        entries = [(item.finding, item.verdict.value, item.evidence, item.suggested_fix) for item in record.triage.triaged]
    else:
        entries = [(finding, None, "", "") for finding in record.findings]
    for finding, verdict, evidence, suggested_fix in entries:
        store.upsert_issue(
            IssueUpsert(
                repo=repo, fingerprint=fingerprint(finding.file, finding.issue),
                severity=finding.severity.value, file=finding.file, line=finding.line, text=finding.issue,
                rationale=finding.rationale, verdict=verdict, evidence=evidence,
                suggested_fix=suggested_fix, run_id=run_id,
            )
        )
