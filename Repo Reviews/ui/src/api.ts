/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import { useEffect, useState } from "react";
import type { IssueStatus, ResolutionMode } from "./types";

async function readError(res: Response): Promise<string> {
  try {
    const body: { error?: string } = await res.json();
    return body.error ?? `HTTP ${res.status}`;
  } catch {
    return `HTTP ${res.status}`;
  }
}

export async function fetchText(url: string): Promise<string> {
  const res = await fetch(url);
  if (!res.ok) throw new Error(await readError(res));
  return res.text();
}

export async function setIssueStatus(issueId: number, status: IssueStatus): Promise<void> {
  const res = await fetch(`/api/issues/${issueId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status }),
  });
  if (!res.ok) throw new Error(await readError(res));
}

export async function startResolution(issueId: number, mode: ResolutionMode): Promise<void> {
  const res = await fetch(`/api/issues/${issueId}/resolve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode }),
  });
  if (!res.ok) throw new Error(await readError(res));
}

export async function cancelResolution(resolutionId: number): Promise<void> {
  const res = await fetch(`/api/resolutions/${resolutionId}/cancel`, { method: "POST" });
  if (!res.ok) throw new Error(await readError(res));
}

export async function decideResolution(resolutionId: number, decision: "approve" | "reject"): Promise<void> {
  const res = await fetch(`/api/resolutions/${resolutionId}/${decision}`, { method: "POST" });
  if (!res.ok) throw new Error(await readError(res));
}

export interface FetchState<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
}

/** GET `url` as JSON, refetching when `url` or `reloadKey` changes. A response only writes state
 * if its request is still the current one, on both the success and the error path. */
export function useFetch<T>(url: string | null, reloadKey: number): FetchState<T> {
  const [state, setState] = useState<FetchState<T>>({ data: null, error: null, loading: url !== null });

  useEffect(() => {
    if (url === null) {
      setState({ data: null, error: null, loading: false });
      return;
    }
    let current = true;
    setState((previous) => ({ ...previous, error: null, loading: true }));
    fetch(url)
      .then(async (res) => {
        if (!res.ok) throw new Error(await readError(res));
        const data: T = await res.json();
        if (current) setState({ data, error: null, loading: false });
      })
      .catch((err: unknown) => {
        if (current) setState({ data: null, error: err instanceof Error ? err.message : String(err), loading: false });
      });
    return () => {
      current = false;
    };
  }, [url, reloadKey]);

  return state;
}
