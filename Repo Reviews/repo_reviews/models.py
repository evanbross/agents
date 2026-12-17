# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Typed shapes for everything that crosses a boundary: agent output and run records."""

from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Severity(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Verdict(StrEnum):
    CONFIRMED = "confirmed"
    FALSE_POSITIVE = "false_positive"
    UNCLEAR = "unclear"


class Finding(BaseModel):
    """One issue reported by the critic agent."""

    model_config = ConfigDict(extra="forbid")

    severity: Severity
    file: str
    line: int
    issue: str
    rationale: str


class CriticReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: list[Finding]


class TriagedFinding(BaseModel):
    """A critic finding after the triage agent has checked it against the code."""

    model_config = ConfigDict(extra="forbid")

    finding: Finding
    verdict: Verdict
    evidence: str  # what the triage agent saw in the code that decided the verdict
    suggested_fix: str  # a plain-language approach; the agent does not edit anything


class TriageReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    triaged: list[TriagedFinding]


@dataclass(frozen=True)
class CheckResult:
    """The outcome of one configured check command."""

    name: str
    command: list[str]
    exit_code: int | None  # None: the command timed out or could not start
    duration_seconds: float
    output_file: str  # path relative to the repo's run directory
    note: str = ""

    @property
    def passed(self) -> bool:
        return self.exit_code == 0
