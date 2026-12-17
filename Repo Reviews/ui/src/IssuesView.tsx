/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import { useMemo, useState } from "react";
import { setIssueStatus, useFetch } from "./api";
import { ACTIVE_STATUSES, filterIssues } from "./issues";
import { ResolutionPanel } from "./ResolutionPanel";
import type { Issue, IssueStatus } from "./types";

const ALL_STATUSES: IssueStatus[] = ["open", "in_progress", "fixed", "dismissed"];
const STATUS_LABELS: Record<IssueStatus, string> = {
  open: "Open",
  in_progress: "In progress",
  fixed: "Fixed",
  dismissed: "Dismissed",
};

interface StatusAction {
  label: string;
  status: IssueStatus;
}

const ACTIONS: Record<IssueStatus, StatusAction[]> = {
  open: [
    { label: "Start", status: "in_progress" },
    { label: "Dismiss", status: "dismissed" },
  ],
  in_progress: [
    { label: "Mark fixed", status: "fixed" },
    { label: "Reopen", status: "open" },
    { label: "Dismiss", status: "dismissed" },
  ],
  fixed: [{ label: "Reopen", status: "open" }],
  dismissed: [{ label: "Reopen", status: "open" }],
};

interface Props {
  reloadKey: number;
  onChanged: () => void;
}

export function IssuesView({ reloadKey, onChanged }: Props) {
  const { data, error, loading } = useFetch<Issue[]>("/api/issues", reloadKey);
  const [statuses, setStatuses] = useState<IssueStatus[]>(ACTIVE_STATUSES);
  const [repo, setRepo] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const issues = data ?? [];
  const repos = useMemo(() => [...new Set(issues.map((issue) => issue.repo))].sort(), [issues]);
  const visible = useMemo(() => filterIssues(issues, { statuses, repo }), [issues, statuses, repo]);

  function toggleStatus(status: IssueStatus) {
    setStatuses((current) => (current.includes(status) ? current.filter((s) => s !== status) : [...current, status]));
  }

  async function changeStatus(issueId: number, status: IssueStatus) {
    if (busyId !== null) return;
    setBusyId(issueId);
    setActionError(null);
    try {
      await setIssueStatus(issueId, status);
      onChanged();
    } catch (err: unknown) {
      setActionError(`Could not update the issue: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusyId(null);
    }
  }

  return (
    <section>
      <div className="filters">
        {ALL_STATUSES.map((status) => (
          <label key={status} className="chip">
            <input type="checkbox" checked={statuses.includes(status)} onChange={() => toggleStatus(status)} />
            {STATUS_LABELS[status]} ({issues.filter((issue) => issue.status === status).length})
          </label>
        ))}
        <select value={repo ?? ""} onChange={(event) => setRepo(event.target.value || null)} aria-label="Repo">
          <option value="">All repos</option>
          {repos.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
      </div>
      {actionError && <p className="error">{actionError}</p>}
      {error && <p className="error">Could not load issues: {error}</p>}
      {loading && !data && <p className="muted">Loading…</p>}
      {data && visible.length === 0 && <p className="muted">No issues match these filters.</p>}
      <ul className="issue-list">
        {visible.map((issue) => (
          <li key={issue.id} className={`issue sev-${issue.severity}`}>
            <button className="issue-head" onClick={() => setExpandedId(expandedId === issue.id ? null : issue.id)}>
              <span className={`badge sev-${issue.severity}`}>{issue.severity}</span>
              {issue.verdict && <span className={`badge verdict-${issue.verdict}`}>{issue.verdict.replace("_", " ")}</span>}
              <span className="issue-title">{issue.text}</span>
              <span className="muted issue-where">
                {issue.repo} · {issue.file}:{issue.line}
              </span>
              <span className="badge status">{STATUS_LABELS[issue.status]}</span>
            </button>
            {expandedId === issue.id && (
              <div className="issue-body">
                <h4>Why it matters</h4>
                <p>{issue.rationale}</p>
                {issue.evidence && (
                  <>
                    <h4>What triage found in the code</h4>
                    <p>{issue.evidence}</p>
                  </>
                )}
                {issue.suggestedFix && (
                  <>
                    <h4>Suggested fix</h4>
                    <p>{issue.suggestedFix}</p>
                  </>
                )}
                <p className="muted">
                  First seen {issue.firstRunId}, last seen {issue.lastRunId}
                </p>
                <ResolutionPanel issueId={issue.id} onChanged={onChanged} />
                <div className="actions">
                  {ACTIONS[issue.status].map((action) => (
                    <button key={action.status} disabled={busyId !== null} onClick={() => void changeStatus(issue.id, action.status)}>
                      {action.label}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
