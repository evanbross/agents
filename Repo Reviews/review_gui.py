# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Serve the review GUI API (and the built UI; run `npm run build` in ui/ first) on loopback only.

    uv run python review_gui.py
"""

from pathlib import Path

from repo_reviews.api import create_app

TOOL_DIR = Path(__file__).resolve().parent
HOST = "127.0.0.1"  # loopback only: the UI can launch agents, so it must not be network-reachable
PORT = 5055


def main() -> None:
    app = create_app(TOOL_DIR / "runs", TOOL_DIR / "reviews.db", TOOL_DIR / "ui" / "dist")
    app.run(host=HOST, port=PORT)


if __name__ == "__main__":
    main()
