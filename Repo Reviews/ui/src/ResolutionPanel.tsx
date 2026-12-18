/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import { useEffect, useRef, useState } from "react";
import { cancelResolution, decideResolution, fetchText, startResolution, useFetch } from "./api";
import { blocksNewResolve, describeEvent, isActive, STATE_LABELS } from "./resolutions";
import type { Resolution, ResolutionMode, TranscriptPage } from "./types";

const POLL_MS = 2000;

interface Props {
  issueId: number;
  onChanged: () => void;
}

function errorText(prefix: string, err: unknown): string {
  return `${prefix}: ${err instanceof Error ? err.message : String(err)}`;
}

/** Resolve buttons plus the latest attempt for one issue. Polls only while an attempt is active:
 * you started it, it is short-lived, and the server has no push channel for it. */
export function ResolutionPanel({ issueId, onChanged }: Props) {
  const [reloadKey, setReloadKey] = useState(0);
  const [starting, setStarting] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const { data, error } = useFetch<Resolution[]>(`/api/issues/${issueId}/resolutions`, reloadKey);
  const latest = data?.[0] ?? null;
  const active = latest !== null && isActive(latest.state);
  const blocked = latest !== null && blocksNewResolve(latest.state);
  const wasActive = useRef(false);

  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setReloadKey((key) => key + 1), POLL_MS);
    return () => clearInterval(timer);
  }, [active]);

  // When an attempt finishes the issue's own status may have changed (it is handed back on a
  // failure): tell the list to reload.
  useEffect(() => {
    if (wasActive.current && !active) onChanged();
    wasActive.current = active;
  }, [active, onChanged]);

  async function start(mode: ResolutionMode) {
    if (starting) return;
    setStarting(true);
    setMessage(null);
    try {
      await startResolution(issueId, mode);
      setReloadKey((key) => key + 1);
      onChanged();
    } catch (err: unknown) {
      setMessage(errorText("Could not start", err));
    } finally {
      setStarting(false);
    }
  }

  async function cancel(resolutionId: number) {
    setMessage(null);
    try {
      await cancelResolution(resolutionId);
    } catch (err: unknown) {
      setMessage(errorText("Could not cancel", err));
    }
  }

  return (
    <div className="resolution">
      <h4>Resolve</h4>
      <div className="actions">
        <button disabled={starting || blocked} onClick={() => void start("agent")}>
          Resolve with agent
        </button>
        <button className="ghost" disabled={starting || blocked} onClick={() => void start("interactive")}>
          Open in Claude Code
        </button>
        {active && latest && (
          <button className="ghost" onClick={() => void cancel(latest.id)}>
            Cancel
          </button>
        )}
      </div>
      <p className="muted">
        Works on a new branch in a separate worktree. Nothing is pushed and your checkout isn't touched.
      </p>
      {message && <p className="error">{message}</p>}
      {error && <p className="error">Could not load resolutions: {error}</p>}
      {latest && (
        <LatestResolution
          key={latest.id}
          resolution={latest}
          reloadKey={reloadKey}
          onDecided={() => {
            setReloadKey((key) => key + 1);
            onChanged();
          }}
        />
      )}
    </div>
  );
}

interface LatestProps {
  resolution: Resolution;
  reloadKey: number;
  onDecided: () => void;
}

function LatestResolution({ resolution, reloadKey, onDecided }: LatestProps) {
  const [diff, setDiff] = useState<string | null>(null);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [deciding, setDeciding] = useState(false);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const transcriptUrl = resolution.mode === "agent" ? `/api/resolutions/${resolution.id}/transcript?after=0` : null;
  const transcript = useFetch<TranscriptPage>(transcriptUrl, reloadKey);
  const lines = (transcript.data?.events ?? []).map(describeEvent).filter((line): line is string => line !== null);

  async function showDiff() {
    setDiffError(null);
    try {
      setDiff(await fetchText(`/api/resolutions/${resolution.id}/diff`));
    } catch (err: unknown) {
      setDiffError(errorText("Could not load the diff", err));
    }
  }

  async function decide(decision: "approve" | "reject") {
    if (deciding) return;
    setDeciding(true);
    setDecisionError(null);
    try {
      await decideResolution(resolution.id, decision);
      onDecided();
    } catch (err: unknown) {
      setDecisionError(errorText(decision === "approve" ? "Could not approve" : "Could not reject", err));
    } finally {
      setDeciding(false);
    }
  }

  const failedChecks = resolution.checks.filter((check) => !check.passed);
  return (
    <div className="resolution-latest">
      <p>
        <span className={`badge ${resolution.state === "failed" ? "bad" : resolution.state === "ready_for_review" ? "ok" : resolution.state === "awaiting_approval" ? "warn" : ""}`}>
          {STATE_LABELS[resolution.state]}
        </span>{" "}
        <code>{resolution.branch}</code>
      </p>
      {resolution.error && <p className="error">{resolution.error}</p>}
      {resolution.state === "opened" && (
        <p className="muted">A Claude Code console opened in {resolution.worktree}. Finish there; merging is up to you.</p>
      )}
      {resolution.state === "awaiting_approval" && (
        <>
          <p>
            The agent's change is committed on <code>{resolution.branch}</code>. <strong>Nothing has been run yet.</strong>{" "}
            Approving runs the project's checks, which execute this code with the project's <code>.env</code> and network
            access, so read the diff first.
          </p>
          <div className="actions">
            <button className="ghost" onClick={() => void showDiff()}>
              Show diff
            </button>
            <button disabled={deciding} onClick={() => void decide("approve")}>
              Approve and run checks
            </button>
            <button className="ghost" disabled={deciding} onClick={() => void decide("reject")}>
              Reject
            </button>
          </div>
          {decisionError && <p className="error">{decisionError}</p>}
          {diffError && <p className="error">{diffError}</p>}
          {diff !== null && <pre className="output">{diff}</pre>}
        </>
      )}
      {resolution.state === "ready_for_review" && (
        <>
          <p>
            {resolution.checks.length === 0
              ? "No checks are configured for this repo."
              : failedChecks.length === 0
                ? `All ${resolution.checks.length} checks passed.`
                : `${failedChecks.length} of ${resolution.checks.length} checks failed: ${failedChecks.map((c) => c.name).join(", ")}.`}
          </p>
          <p className="muted">
            Committed on <code>{resolution.branch}</code> in {resolution.worktree}. Review it, then merge it yourself.
          </p>
          <div className="actions">
            <button className="ghost" onClick={() => void showDiff()}>
              Show diff
            </button>
          </div>
          {diffError && <p className="error">{diffError}</p>}
          {diff !== null && <pre className="output">{diff}</pre>}
        </>
      )}
      {lines.length > 0 && (
        <details open={isActive(resolution.state)}>
          <summary>Agent transcript ({lines.length})</summary>
          <pre className="output">{lines.join("\n")}</pre>
        </details>
      )}
    </div>
  );
}
