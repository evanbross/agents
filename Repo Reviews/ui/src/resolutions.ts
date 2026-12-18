/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import type { ResolutionState, TranscriptEvent } from "./types";

export const STATE_LABELS: Record<ResolutionState, string> = {
  queued: "Queued",
  running: "Agent working",
  checking: "Running checks",
  awaiting_approval: "Waiting for your approval",
  rejected: "Rejected",
  ready_for_review: "Ready for review",
  no_changes: "No changes made",
  failed: "Failed",
  cancelled: "Cancelled",
  opened: "Claude Code opened",
};

const ACTIVE_STATES: ResolutionState[] = ["queued", "running", "checking"];

export function isActive(state: ResolutionState): boolean {
  return ACTIVE_STATES.includes(state);
}

/** True while this attempt still owns the issue's worktree, so another can't start. It matches the
 * server's one-live-resolution-per-issue index: active, or committed and waiting for approval. */
export function blocksNewResolve(state: ResolutionState): boolean {
  return isActive(state) || state === "awaiting_approval";
}

const MAX_LINE_CHARS = 240;

function clip(text: string): string {
  const oneLine = text.replace(/\s+/g, " ").trim();
  return oneLine.length > MAX_LINE_CHARS ? `${oneLine.slice(0, MAX_LINE_CHARS)}…` : oneLine;
}

/** One readable line for a transcript event, or null for events that aren't worth showing
 * (system/rate-limit notices, tool results). */
export function describeEvent(event: TranscriptEvent): string | null {
  if (event.type === "result") return event.result ? `Done: ${clip(event.result)}` : null;
  if (event.type !== "assistant") return null;
  const lines: string[] = [];
  for (const block of event.message?.content ?? []) {
    if (block.type === "text" && block.text) lines.push(clip(block.text));
    if (block.type === "tool_use" && block.name) {
      const target = block.input?.file_path ?? block.input?.command ?? block.input?.pattern ?? "";
      lines.push(`→ ${block.name} ${clip(String(target))}`.trim());
    }
  }
  return lines.length > 0 ? lines.join("\n") : null;
}
