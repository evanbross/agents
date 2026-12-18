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

export type ResolutionMode = "agent" | "interactive";
export type ResolutionState =
  | "queued"
  | "running"
  | "checking"
  | "awaiting_approval"
  | "rejected"
  | "ready_for_review"
  | "no_changes"
  | "failed"
  | "cancelled"
  | "opened";

export interface ResolutionCheck {
  name: string;
  exit_code: number | null;
  note: string;
  passed: boolean;
}

export interface Resolution {
  id: number;
  issueId: number;
  mode: ResolutionMode;
  state: ResolutionState;
  branch: string;
  worktree: string;
  baseSha: string;
  commitSha: string | null;
  model: string;
  error: string;
  checks: ResolutionCheck[];
  startedAt: string;
  finishedAt: string | null;
}

/** One line of the agent's stream-json transcript. Only the parts the UI reads are typed. */
export interface TranscriptEvent {
  type: string;
  result?: string;
  message?: { content?: Array<{ type: string; text?: string; name?: string; input?: Record<string, unknown> }> };
}

export interface TranscriptPage {
  events: TranscriptEvent[];
  next: number;
}
