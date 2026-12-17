# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Entry point: one program with two commands.

    repo-reviews run [--incremental]   # the nightly review
    repo-reviews gui                   # the review GUI on http://127.0.0.1:5055
    (both accept --home DIR to choose where repos.toml and results live)
"""

import argparse
from pathlib import Path

from repo_reviews.api import create_app
from repo_reviews.paths import resolve_paths
from repo_reviews.runner import run_review

HOST = "127.0.0.1"  # loopback only: the UI can launch agents, so it must not be network-reachable
PORT = 5055


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="repo-reviews", description="Nightly agentic code review.")
    parser.add_argument("--home", type=Path, default=None, help="Folder with repos.toml; results are written here.")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="Review every repo in repos.toml.")
    run_parser.add_argument(
        "--incremental", action="store_true", help="Only commits since the last run, not the whole project."
    )
    commands.add_parser("gui", help="Serve the review GUI.")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    paths = resolve_paths(args.home)
    if args.command == "run":
        run_review(paths, args.incremental)
    else:
        create_app(paths.runs_dir, paths.db_path, paths.ui_dist).run(host=HOST, port=PORT)


if __name__ == "__main__":
    main()
