# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Removing a resolution's worktree and branch. The paths come from the database, so every
removal is confined to the tool's own work folder, and nothing here follows a link out of it."""

import logging
import os
import shutil
import stat
import sys
from collections.abc import Callable
from pathlib import Path

from repo_reviews.shell import run

log = logging.getLogger("repo_review")


class UnsafeWorktreePathError(ValueError):
    """A worktree path that is not inside the work folder; it is never deleted."""


LONG_PATH_PREFIX = "\\\\?\\"  # Windows' opt-out from the 260-character path limit


def _long_path(path: Path) -> str:
    """A .venv or node_modules inside a worktree easily exceeds Windows' 260-character limit, which
    is what broke 'git worktree remove' on the first real run."""
    text = str(path)
    if sys.platform == "win32" and not text.startswith(LONG_PATH_PREFIX):
        return LONG_PATH_PREFIX + text
    return text


def _clear_readonly_and_retry(function: Callable[[str], object], path: str, _error: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)
    function(path)


def remove_worktree(repo_dir: Path, worktree: Path, work_dir: Path) -> None:
    """Delete a worktree directory ourselves, then have git forget it. A missing worktree is fine.

    Deliberately NOT 'git worktree remove': Git for Windows 2.45 follows an untracked junction inside
    the worktree and deletes the contents of whatever it points to (verified, and covered by a test).
    A worktree holds code an agent wrote and the checks ran, so it must never be allowed to point the
    cleanup at a real folder. shutil.rmtree deletes a link without following it.

    Raises UnsafeWorktreePathError, deleting nothing, unless the worktree is inside work_dir."""
    root = work_dir.resolve()
    target = worktree.resolve()  # resolves a link, so a worktree path that is really a link out is refused
    if target == root or root not in target.parents:
        raise UnsafeWorktreePathError(f"{worktree} is not inside {work_dir}")
    if target.exists():
        shutil.rmtree(_long_path(target), onexc=_clear_readonly_and_retry)
    run(["git", "worktree", "prune"], cwd=repo_dir, check=False)  # the directory is gone, so git drops its record


def branch_has_work(repo_dir: Path, branch: str, base_sha: str) -> bool:
    """True when the branch has commits beyond the one it was created from."""
    tip = run(["git", "rev-parse", "--verify", "--quiet", branch], cwd=repo_dir, check=False)
    return tip.returncode == 0 and tip.stdout.strip() != base_sha


def delete_branch(repo_dir: Path, branch: str) -> None:
    """Delete a local branch (force: it is unmerged by design). A missing branch is not an error."""
    run(["git", "branch", "-D", branch], cwd=repo_dir, check=False)
