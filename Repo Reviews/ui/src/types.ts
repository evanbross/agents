/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
// Shapes returned by the review API (repo_reviews/api.py). The single place they are declared.

export type IssueStatus = "open" | "in_progress" | "fixed" | "dismissed";
export type Severity = "high" | "medium" | "low";
export type Verdict = "confirmed" | "false_positive" | "unclear";

export interface RunSummary {
  id: string;
  repoCount: number;
  failedCheckCount: number;
}

export interface CheckSummary {
  id: number;
  name: string;
  exitCode: number | null;
  durationSeconds: number;
  note: string;
}

export interface RepoRun {
  repo: string;
  headSha: string;
  skippedReason: string;
  agentError: string;
  summaryMd: string;
  checks: CheckSummary[];
}

export interface RunDetail {
  id: string;
  repos: RepoRun[];
}

export interface Issue {
  id: number;
  repo: string;
  severity: Severity;
  file: string;
  line: number;
  text: string;
  rationale: string;
  verdict: Verdict | null;
  evidence: string;
  suggestedFix: string;
  status: IssueStatus;
  firstRunId: string;
  lastRunId: string;
}
