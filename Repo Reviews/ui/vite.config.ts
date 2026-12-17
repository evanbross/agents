/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The API (review_gui.py) listens on loopback only; in dev, Vite proxies /api to it.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:5055" } },
  test: { environment: "node" },
});
