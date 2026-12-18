/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import { describe, expect, it } from "vitest";
import { blocksNewResolve, describeEvent, isActive } from "./resolutions";

describe("describeEvent", () => {
  it("shows assistant text and tool calls, and the final result", () => {
    expect(
      describeEvent({
        type: "assistant",
        message: {
          content: [
            { type: "text", text: "Reading the file" },
            { type: "tool_use", name: "Edit", input: { file_path: "m.py" } },
          ],
        },
      }),
    ).toBe("Reading the file\n→ Edit m.py");
    expect(describeEvent({ type: "result", result: "Fixed it." })).toBe("Done: Fixed it.");
  });

  it("hides events that are noise", () => {
    expect(describeEvent({ type: "system" })).toBeNull();
    expect(describeEvent({ type: "rate_limit_event" })).toBeNull();
    expect(describeEvent({ type: "assistant", message: { content: [] } })).toBeNull();
  });

  it("clips very long lines", () => {
    const line = describeEvent({ type: "result", result: "x".repeat(1000) });
    expect(line?.length).toBeLessThan(260);
    expect(line?.endsWith("…")).toBe(true);
  });
});

describe("isActive", () => {
  it("is true only while work is still happening", () => {
    expect(["queued", "running", "checking"].every((s) => isActive(s as never))).toBe(true);
    expect(["ready_for_review", "no_changes", "failed", "cancelled", "opened"].some((s) => isActive(s as never))).toBe(false);
  });
});

describe("blocksNewResolve", () => {
  it("also blocks while a committed change waits for approval, but not once it is decided", () => {
    expect(isActive("awaiting_approval")).toBe(false); // nothing is running, so no polling
    expect(blocksNewResolve("awaiting_approval")).toBe(true);
    expect(blocksNewResolve("running")).toBe(true);
    expect(["ready_for_review", "rejected", "failed", "no_changes", "cancelled", "opened"].some((s) => blocksNewResolve(s as never))).toBe(false);
  });
});
