# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Nightly agentic review of every repo in repos.toml.

    uv run python repo_review.py               # whole project (default)
    uv run python repo_review.py --incremental # only commits since the last run

Writes runs/<timestamp>/SUMMARY.md (the morning briefing) plus per-repo detail.
Verify-only: nothing is pushed and no project file is touched.
"""

import argparse
import logging
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from repo_reviews.config import ConfigError, load_repo_names
from repo_reviews.pipeline import review_repo

TOOL_DIR = Path(__file__).resolve().parent
SCAN_BASE = TOOL_DIR.parents[1]  # this script lives at SCAN_BASE/agents/Repo Reviews/
RUNS_DIR = TOOL_DIR / "runs"
STATE_DIR = TOOL_DIR / "state"
LOG_DIR = TOOL_DIR / "logs"

log = logging.getLogger("repo_review")


def setup_logging() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.log"
    log.setLevel(logging.DEBUG)
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%H:%M:%S"))
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s (%(filename)s:%(lineno)d): %(message)s")
    )
    log.addHandler(console)
    log.addHandler(file_handler)
    return log_file


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Nightly agentic code review for configured repos.")
    parser.add_argument(
        "--incremental",
        action="store_true",
        help="Review only commits since the last reviewed sha, instead of the whole project.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    log_file = setup_logging()
    log.info("Starting repo review (%s). Log: %s", "incremental" if args.incremental else "whole project", log_file)

    run_dir = RUNS_DIR / datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    sections: list[str] = []
    for repo_name in load_repo_names(TOOL_DIR / "repos.toml"):
        try:
            summary_path = review_repo(SCAN_BASE / repo_name, run_dir, STATE_DIR, args.incremental)
        except (ConfigError, subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
            # One broken repo must not block the rest; the failure goes in the morning report.
            log.exception("[%s] Review failed.", repo_name)
            sections.append(f"# {repo_name}\n\n**Review failed:** {type(exc).__name__}: {exc}\n")
            continue
        if summary_path is not None:
            sections.append(summary_path.read_text(encoding="utf-8"))

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "SUMMARY.md").write_text("\n---\n\n".join(sections) or "Nothing to review.\n", encoding="utf-8")
    log.info("Done. Morning briefing: %s", run_dir / "SUMMARY.md")


if __name__ == "__main__":
    main()
