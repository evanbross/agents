# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""The nightly run: review every configured repo and write the morning briefing."""

import logging
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from repo_reviews.config import ConfigError, load_repos_file
from repo_reviews.paths import AppPaths
from repo_reviews.pipeline import review_repo

log = logging.getLogger("repo_review")


def setup_logging(log_dir: Path) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.log"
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


# ai: claude-sonnet-5-5 | 2026-12-17
def run_review(paths: AppPaths, incremental: bool) -> Path:
    """Review every repo in repos.toml; return the path of the combined SUMMARY.md."""
    log_file = setup_logging(paths.log_dir)
    log.info("Starting repo review (%s). Log: %s", "incremental" if incremental else "whole project", log_file)

    repos_file = load_repos_file(paths.repos_file)
    scan_base = Path(repos_file.scan_base) if repos_file.scan_base else paths.home.parents[1]
    run_dir = paths.runs_dir / datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    sections: list[str] = []
    for repo_name in repos_file.repos:
        try:
            summary_path = review_repo(scan_base / repo_name, run_dir, paths.state_dir, incremental)
        except (ConfigError, subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
            # One broken repo must not block the rest; the failure goes in the morning report.
            log.exception("[%s] Review failed.", repo_name)
            sections.append(f"# {repo_name}\n\n**Review failed:** {type(exc).__name__}: {exc}\n")
            continue
        if summary_path is not None:
            sections.append(summary_path.read_text(encoding="utf-8"))

    run_dir.mkdir(parents=True, exist_ok=True)
    summary = run_dir / "SUMMARY.md"
    summary.write_text("\n---\n\n".join(sections) or "Nothing to review.\n", encoding="utf-8")
    log.info("Done. Morning briefing: %s", summary)
    return summary
