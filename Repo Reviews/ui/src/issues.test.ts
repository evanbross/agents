/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import { describe, expect, it } from "vitest";
import { ACTIVE_STATUSES, filterIssues, formatRunId } from "./issues";
import type { Issue } from "./types";

function issue(id: number, repo: string, status: Issue["status"]): Issue {
  return {
    id, repo, status, severity: "high", file: "a.py", line: 1, text: "t", rationale: "r",
    verdict: "confirmed", evidence: "e", suggestedFix: "f", firstRunId: "x", lastRunId: "x",
  };
}

describe("filterIssues", () => {
  const all = [issue(1, "a", "open"), issue(2, "b", "fixed"), issue(3, "b", "in_progress")];

  it("keeps only the chosen statuses", () => {
    expect(filterIssues(all, { statuses: ACTIVE_STATUSES, repo: null }).map((i) => i.id)).toEqual([1, 3]);
  });

  it("narrows by repo", () => {
    expect(filterIssues(all, { statuses: ["open", "fixed", "in_progress"], repo: "b" }).map((i) => i.id)).toEqual([2, 3]);
  });
});

describe("formatRunId", () => {
  it("formats a timestamp folder name", () => {
    expect(formatRunId("20261217_010000")).toBe("2026-12-17 01:00 UTC");
  });
  it("passes through anything else", () => {
    expect(formatRunId("weird")).toBe("weird");
  });
});
