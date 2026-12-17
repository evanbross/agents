# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Where the tool keeps its data and finds its bundled UI, both from source and frozen."""

import sys
from dataclasses import dataclass
from pathlib import Path

SOURCE_HOME = Path(__file__).resolve().parents[1]  # "Repo Reviews/" when running from source


@dataclass(frozen=True)
class AppPaths:
    home: Path  # holds repos.toml and everything the tool writes
    ui_dist: Path  # the built React UI

    @property
    def repos_file(self) -> Path:
        return self.home / "repos.toml"

    @property
    def runs_dir(self) -> Path:
        return self.home / "runs"

    @property
    def state_dir(self) -> Path:
        return self.home / "state"

    @property
    def log_dir(self) -> Path:
        return self.home / "logs"

    @property
    def work_dir(self) -> Path:
        return self.home / "work"  # one git worktree per resolution

    @property
    def resolutions_dir(self) -> Path:
        return self.home / "resolutions"  # task prompt, transcript and check output per resolution

    @property
    def db_path(self) -> Path:
        return self.home / "reviews.db"


def resolve_paths(home_override: Path | None) -> AppPaths:
    """Frozen: data lives beside the .exe (or --home) and the UI is unpacked from the bundle.
    From source: data lives in the project folder and the UI is ui/dist."""
    if getattr(sys, "frozen", False):
        home = home_override or Path(sys.executable).resolve().parent
        bundle_root = Path(str(getattr(sys, "_MEIPASS")))  # noqa: B009 -- PyInstaller's unpack dir; not in typeshed, so attribute access fails pyright
        return AppPaths(home=home, ui_dist=bundle_root / "ui_dist")
    return AppPaths(home=home_override or SOURCE_HOME, ui_dist=SOURCE_HOME / "ui" / "dist")
