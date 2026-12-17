/*!
 * Copyright (c) 2026 ZombieTech LLC. All rights reserved.
 *
 * SPDX-License-Identifier: PolyForm-Strict-1.0.0
 * See LICENSE in the project root for the full terms.
 *
 * Licensing inquiries: license@zombietech.biz
 */
import { useCallback, useEffect, useState } from "react";
import { IssuesView } from "./IssuesView";
import { RunsView } from "./RunsView";

type View = "issues" | "runs";

export function App() {
  const [view, setView] = useState<View>("issues");
  const [reloadKey, setReloadKey] = useState(0);
  const reload = useCallback(() => setReloadKey((key) => key + 1), []);

  // New overnight results appear when you come back to the tab; no polling needed.
  useEffect(() => {
    window.addEventListener("focus", reload);
    return () => window.removeEventListener("focus", reload);
  }, [reload]);

  return (
    <div className="app">
      <header className="topbar">
        <h1>Repo Reviews</h1>
        <nav>
          <button className={view === "issues" ? "tab active" : "tab"} onClick={() => setView("issues")}>
            Issues
          </button>
          <button className={view === "runs" ? "tab active" : "tab"} onClick={() => setView("runs")}>
            Runs
          </button>
        </nav>
        <button className="ghost" onClick={reload}>
          Refresh
        </button>
      </header>
      <main>
        {view === "issues" ? <IssuesView reloadKey={reloadKey} onChanged={reload} /> : <RunsView reloadKey={reloadKey} />}
      </main>
    </div>
  );
}
