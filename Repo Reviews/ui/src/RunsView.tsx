/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import { fetchText, useFetch } from "./api";
import { formatRunId } from "./issues";
import type { CheckSummary, RepoRun, RunDetail, RunSummary } from "./types";

function CheckRow({ check }: { check: CheckSummary }) {
  const [open, setOpen] = useState(false);
  const [output, setOutput] = useState<string | null>(null);
  const [outputError, setOutputError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || output !== null) return;
    let current = true;
    fetchText(`/api/checks/${check.id}/output`)
      .then((text) => {
        if (current) setOutput(text);
      })
      .catch((err: unknown) => {
        if (current) setOutputError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      current = false;
    };
  }, [open, output, check.id]);

  const passed = check.exitCode === 0;
  const result = passed ? "passed" : check.exitCode === null ? check.note || "did not run" : `failed (exit ${check.exitCode})`;

  return (
    <li>
      <button className="check-head" onClick={() => setOpen((value) => !value)}>
        <span className={passed ? "badge ok" : "badge bad"}>{passed ? "PASS" : "FAIL"}</span>
        <span>{check.name}</span>
        <span className="muted">
          {result} · {check.durationSeconds}s
        </span>
      </button>
      {open && (outputError ? <p className="error">{outputError}</p> : <pre className="output">{output ?? "Loading…"}</pre>)}
    </li>
  );
}

function RepoSection({ repoRun }: { repoRun: RepoRun }) {
  return (
    <article className="repo-run">
      <h3>
        {repoRun.repo} <span className="muted">@ {repoRun.headSha.slice(0, 8)}</span>
      </h3>
      {repoRun.skippedReason && <p className="error">Checks skipped: {repoRun.skippedReason}</p>}
      {repoRun.agentError && <p className="error">Review agents did not finish: {repoRun.agentError}</p>}
      {repoRun.checks.length > 0 && <ul className="checks">{repoRun.checks.map((check) => <CheckRow key={check.id} check={check} />)}</ul>}
      <div className="summary">
        <ReactMarkdown>{repoRun.summaryMd}</ReactMarkdown>
      </div>
    </article>
  );
}

export function RunsView({ reloadKey }: { reloadKey: number }) {
  const runs = useFetch<RunSummary[]>("/api/runs", reloadKey);
  const [chosenId, setChosenId] = useState<string | null>(null);
  const selectedId = chosenId ?? runs.data?.[0]?.id ?? null;
  const detail = useFetch<RunDetail>(selectedId ? `/api/runs/${selectedId}` : null, reloadKey);

  return (
    <div className="runs">
      <aside>
        {runs.error && <p className="error">Could not load runs: {runs.error}</p>}
        {runs.data?.length === 0 && <p className="muted">No runs yet. Run repo_review.py first.</p>}
        <ul>
          {runs.data?.map((run) => (
            <li key={run.id}>
              <button className={run.id === selectedId ? "run active" : "run"} onClick={() => setChosenId(run.id)}>
                {formatRunId(run.id)}
                <span className="muted">
                  {run.repoCount} {run.repoCount === 1 ? "repo" : "repos"}{run.failedCheckCount > 0 ? ` · ${run.failedCheckCount} failing` : ""}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </aside>
      <section>
        {detail.error && <p className="error">Could not load run: {detail.error}</p>}
        {detail.loading && !detail.data && <p className="muted">Loading…</p>}
        {detail.data?.repos.map((repoRun) => <RepoSection key={repoRun.repo} repoRun={repoRun} />)}
      </section>
    </div>
  );
}
