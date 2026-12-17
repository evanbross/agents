# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""The three LLM stages. None of them edits code: fixing is a deliberate, separate action."""

import json
import logging
import tempfile
from pathlib import Path

from pydantic import BaseModel, ValidationError

from repo_reviews.models import CheckResult, CriticReport, Finding, TriageReport
from repo_reviews.shell import run

log = logging.getLogger("repo_review")

CRITIC_TIMEOUT_SECONDS = 1200
TRIAGE_TIMEOUT_SECONDS = 1800
DIGEST_TIMEOUT_SECONDS = 600
READ_ONLY_TOOLS = "Read,Grep,Glob"  # triage and digest can look but never write
OUTPUT_TAIL_LINES = 60


class AgentOutputError(ValueError):
    """An agent returned something that does not match its declared schema."""


# ai: claude-sonnet-5-5 | 2026-12-17
def run_critic(worktree: Path, scope_prompt: str) -> list[Finding]:
    """Codex reviews in a read-only sandbox and must answer in the CriticReport schema."""
    prompt = (
        f"{scope_prompt} Identify real bugs, security flaws, race conditions, or edge cases. "
        "Ignore style nitpicks."
    )
    with tempfile.TemporaryDirectory(prefix="critic_") as tmp_dir:
        schema_path = Path(tmp_dir) / "schema.json"
        review_path = Path(tmp_dir) / "review.json"
        schema_path.write_text(json.dumps(CriticReport.model_json_schema()), encoding="utf-8")
        run(
            ["codex", "exec", "--sandbox", "read-only", "--output-schema", str(schema_path),
             "-o", str(review_path), prompt],
            cwd=worktree,
            timeout=CRITIC_TIMEOUT_SECONDS,
        )
        return _parse(CriticReport, review_path.read_text(encoding="utf-8")).findings


# ai: claude-sonnet-5-5 | 2026-12-17
def run_triage(worktree: Path, findings: list[Finding]) -> TriageReport:
    """Claude verifies each finding against the code. Read-only: it reports, it never fixes."""
    prompt = (
        "A code reviewer reported these findings:\n"
        f"{json.dumps([finding.model_dump(mode='json') for finding in findings], indent=2)}\n\n"
        "For each one, read the code and decide: 'confirmed' (a real defect), 'false_positive', "
        "or 'unclear'. Give the concrete evidence from the code that decided it, and for confirmed "
        "findings describe the fix in plain words. Do not edit anything. Return every finding."
    )
    structured = _claude_json(worktree, prompt, TriageReport, TRIAGE_TIMEOUT_SECONDS, max_turns=30)
    return _parse(TriageReport, json.dumps(structured))


# ai: claude-sonnet-5-5 | 2026-12-17
def run_digest(
    worktree: Path,
    repo_name: str,
    head_sha: str,
    results: list[CheckResult],
    check_dir: Path,
    triage: TriageReport | None,
    skipped_reason: str,
) -> str:
    """One markdown briefing: what failed, what is real, what to do first."""
    sections = [f"Repo: {repo_name} at commit {head_sha[:8]}."]
    if skipped_reason:
        sections.append(f"Checks were NOT run: {skipped_reason}")
    for result in results:
        status = "PASSED" if result.passed else f"FAILED (exit {result.exit_code}) {result.note}".strip()
        entry = f"Check '{result.name}': {status} in {result.duration_seconds}s."
        if not result.passed:
            tail = _tail(check_dir / result.output_file, OUTPUT_TAIL_LINES)
            entry += f"\nLast {OUTPUT_TAIL_LINES} lines of output:\n{tail}"
        sections.append(entry)
    if triage is not None:
        sections.append("Triaged review findings:\n" + triage.model_dump_json(indent=2))
    prompt = (
        "You are writing the morning briefing for a developer who was asleep during an overnight "
        "code review run. Using only the data below, write concise markdown: a one-line verdict, "
        "then what to address first and why (confirmed findings and failing checks, most severe "
        "first), then a short 'dismissed' list of false positives. Do not invent problems.\n\n"
        + "\n\n".join(sections)
    )
    completed = run(
        ["claude", "-p", prompt, "--allowedTools", READ_ONLY_TOOLS, "--max-turns", "10",
         "--output-format", "json"],
        cwd=worktree,
        timeout=DIGEST_TIMEOUT_SECONDS,
        check=False,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise AgentOutputError(f"digest agent returned unparseable output (exit {completed.returncode})") from exc
    if payload.get("is_error") or not payload.get("result"):
        raise AgentOutputError(f"digest agent failed: {payload.get('subtype', 'no result')}")
    return str(payload["result"])


def _claude_json[ModelT: BaseModel](
    worktree: Path, prompt: str, model: type[ModelT], timeout: int, max_turns: int
) -> object:
    completed = run(
        ["claude", "-p", prompt, "--allowedTools", READ_ONLY_TOOLS, "--max-turns", str(max_turns),
         "--output-format", "json", "--json-schema", json.dumps(model.model_json_schema())],
        cwd=worktree,
        timeout=timeout,
        check=False,  # a max-turns stop should surface as a clear error below, not a bare exit code
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise AgentOutputError(f"agent returned unparseable output (exit {completed.returncode})") from exc
    if payload.get("is_error") or "structured_output" not in payload:
        raise AgentOutputError(f"agent did not return structured output: {payload.get('subtype', 'unknown')}")
    return payload["structured_output"]


def _parse[ModelT: BaseModel](model: type[ModelT], raw: str) -> ModelT:
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        raise AgentOutputError(f"{model.__name__} did not match its schema: {exc}") from exc


def _tail(path: Path, lines: int) -> str:
    return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
