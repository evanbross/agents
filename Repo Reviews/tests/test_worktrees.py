# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from repo_reviews.worktrees import (
    LONG_PATH_PREFIX,
    UnsafeWorktreePathError,
    branch_has_work,
    delete_branch,
    remove_worktree,
)


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, text=True, capture_output=True, check=True
    )
    return result.stdout.strip()


def _link_dir(link: Path, target: Path) -> None:
    """A directory link without needing admin rights: a junction on Windows, a symlink elsewhere."""
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, link, target_is_directory=True)


class Layout:
    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "f.txt").write_text("x", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "init")
        self.base_sha = _git(self.repo, "rev-parse", "HEAD")
        self.work_dir = tmp_path / "work"
        self.work_dir.mkdir()

    def add_worktree(self, name: str, branch: str) -> Path:
        worktree = self.work_dir / name
        _git(self.repo, "worktree", "add", "-q", "-b", branch, str(worktree), self.base_sha)
        return worktree

    def registered(self, worktree: Path) -> bool:
        return worktree.name in _git(self.repo, "worktree", "list")


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    return Layout(tmp_path)


def test_a_worktree_is_removed_and_forgotten_by_git(layout: Layout) -> None:
    worktree = layout.add_worktree("wt", "evan-fix-1")
    remove_worktree(layout.repo, worktree, layout.work_dir)
    assert not worktree.exists()
    assert not layout.registered(worktree)


def test_a_missing_worktree_is_not_an_error(layout: Layout) -> None:
    remove_worktree(layout.repo, layout.work_dir / "never-existed", layout.work_dir)


@pytest.mark.skipif(sys.platform != "win32", reason="the 260-character limit is a Windows one")
def test_a_tree_deeper_than_the_windows_path_limit_is_removed(layout: Layout) -> None:
    """The first real run: git worktree remove failed with 'Filename too long' on a .venv."""
    worktree = layout.add_worktree("wt", "evan-fix-1")
    deep = worktree / Path(*["a_long_directory_name_to_eat_the_path_budget"] * 8)
    os.makedirs(LONG_PATH_PREFIX + str(deep))
    (deep / "leaf.txt").write_text("x", encoding="utf-8") if len(str(deep)) < 250 else Path(LONG_PATH_PREFIX + str(deep / "leaf.txt")).write_text("x", encoding="utf-8")
    assert len(str(deep)) > 260

    remove_worktree(layout.repo, worktree, layout.work_dir)

    assert not Path(LONG_PATH_PREFIX + str(worktree)).exists()


def test_a_read_only_file_does_not_block_removal(layout: Layout) -> None:
    worktree = layout.add_worktree("wt", "evan-fix-1")
    locked = worktree / "locked.txt"
    locked.write_text("x", encoding="utf-8")
    locked.chmod(stat.S_IREAD)
    remove_worktree(layout.repo, worktree, layout.work_dir)
    assert not worktree.exists()


def test_a_link_inside_the_worktree_is_removed_not_followed(layout: Layout, tmp_path: Path) -> None:
    """The dangerous failure: a recursive delete following a junction into a real folder
    (here standing in for ../infra) and emptying it."""
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("keep me", encoding="utf-8")
    worktree = layout.add_worktree("wt", "evan-fix-1")
    _link_dir(worktree / "linked", precious)

    remove_worktree(layout.repo, worktree, layout.work_dir)

    assert not worktree.exists()
    assert (precious / "keep.txt").read_text(encoding="utf-8") == "keep me"


def test_paths_outside_the_work_folder_are_refused_and_left_alone(layout: Layout, tmp_path: Path) -> None:
    elsewhere = tmp_path / "somewhere-else"
    elsewhere.mkdir()
    (elsewhere / "important.txt").write_text("x", encoding="utf-8")
    for bad in (elsewhere, layout.work_dir, layout.work_dir.parent, layout.work_dir / ".." / "somewhere-else"):
        with pytest.raises(UnsafeWorktreePathError):
            remove_worktree(layout.repo, bad, layout.work_dir)
    assert (elsewhere / "important.txt").exists()
    assert layout.work_dir.exists()


def test_a_worktree_path_that_is_really_a_link_out_of_the_work_folder_is_refused(layout: Layout, tmp_path: Path) -> None:
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("keep me", encoding="utf-8")
    _link_dir(layout.work_dir / "sneaky", precious)  # a tampered database row pointing here

    with pytest.raises(UnsafeWorktreePathError):
        remove_worktree(layout.repo, layout.work_dir / "sneaky", layout.work_dir)
    assert (precious / "keep.txt").exists()


def test_branch_work_detection_and_deletion(layout: Layout) -> None:
    worktree = layout.add_worktree("wt", "evan-fix-1")
    assert branch_has_work(layout.repo, "evan-fix-1", layout.base_sha) is False  # created, nothing committed
    (worktree / "g.txt").write_text("y", encoding="utf-8")
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-q", "-m", "fix")
    assert branch_has_work(layout.repo, "evan-fix-1", layout.base_sha) is True
    assert branch_has_work(layout.repo, "no-such-branch", layout.base_sha) is False

    remove_worktree(layout.repo, worktree, layout.work_dir)
    delete_branch(layout.repo, "evan-fix-1")
    delete_branch(layout.repo, "evan-fix-1")  # already gone: not an error
    assert "evan-fix-1" not in _git(layout.repo, "branch", "--list")
