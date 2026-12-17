/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import type { Issue, IssueStatus } from "./types";

export const ACTIVE_STATUSES: IssueStatus[] = ["open", "in_progress"];

export interface IssueFilter {
  statuses: IssueStatus[];
  repo: string | null;
}

export function filterIssues(issues: Issue[], filter: IssueFilter): Issue[] {
  return issues.filter(
    (issue) => filter.statuses.includes(issue.status) && (filter.repo === null || issue.repo === filter.repo),
  );
}

/** "20261217_010000" -> "2026-12-17 01:00" (the folder name is a UTC timestamp). */
export function formatRunId(runId: string): string {
  const match = /^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})\d{2}$/.exec(runId);
  return match ? `${match[1]}-${match[2]}-${match[3]} ${match[4]}:${match[5]} UTC` : runId;
}
