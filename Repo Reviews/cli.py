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
import logging
from pathlib import Path

from repo_reviews.api import create_app
from repo_reviews.caddy_route import publish_gui_route
from repo_reviews.config import ConfigError, load_repos_file, resolve_scan_base
from repo_reviews.network import HOST, PORT
from repo_reviews.paths import AppPaths, resolve_paths
from repo_reviews.resolver import Resolver
from repo_reviews.runner import run_review, setup_logging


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


def build_resolver(paths: AppPaths) -> Resolver | None:
    """Resolving needs to know where the repos are; without a readable repos.toml the GUI
    still works for reviewing, with the Resolve button disabled."""
    try:
        scan_base = resolve_scan_base(load_repos_file(paths.repos_file), paths.home)
    except (ConfigError, OSError) as exc:
        logging.getLogger("repo_review").warning("Resolve disabled: cannot read %s (%s)", paths.repos_file, exc)
        return None
    return Resolver(scan_base, paths.work_dir, paths.resolutions_dir, paths.db_path)


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    paths = resolve_paths(args.home)
    if args.command == "run":
        run_review(paths, args.incremental)
    else:
        setup_logging(paths.log_dir)
        resolver = build_resolver(paths)
        publish_gui_route()
        create_app(paths.runs_dir, paths.db_path, paths.ui_dist, resolver).run(host=HOST, port=PORT)


if __name__ == "__main__":
    main()
