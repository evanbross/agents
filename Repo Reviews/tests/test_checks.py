# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
import sys
from pathlib import Path

import pytest

from repo_reviews.checks import (
    copy_untracked_files,
    detect_checks,
    failed_prerequisites,
    link_sibling_dirs,
    remove_links,
    run_checks,
)
from repo_reviews.config import CommandSpec, ProjectConfig


def _python(name: str, code: str) -> CommandSpec:
    return CommandSpec(name=name, command=[sys.executable, "-c", code])


def test_all_checks_run_even_after_a_failure(tmp_path: Path) -> None:
    results = run_checks(
        [_python("bad", "raise SystemExit(3)"), _python("good", "print('ok')")], tmp_path, tmp_path / "out"
    )
    assert [result.exit_code for result in results] == [3, 0]
    assert (tmp_path / "out" / "good.txt").read_text(encoding="utf-8").count("ok") >= 1


def test_missing_executable_is_recorded_not_raised(tmp_path: Path) -> None:
    spec = CommandSpec(name="nope", command=["definitely-not-a-real-binary"])
    [result] = run_checks([spec], tmp_path, tmp_path / "out")
    assert result.exit_code is None
    assert "not installed" in result.note


def test_timeout_is_recorded(tmp_path: Path) -> None:
    spec = CommandSpec(name="slow", command=[sys.executable, "-c", "import time; time.sleep(5)"], timeout_seconds=1)
    [result] = run_checks([spec], tmp_path, tmp_path / "out")
    assert result.exit_code is None
    assert "timed out" in result.note


def test_failed_prerequisite_is_named(tmp_path: Path) -> None:
    config = ProjectConfig(prerequisites=[_python("db", "raise SystemExit(1)"), _python("net", "pass")])
    assert failed_prerequisites(config, tmp_path) == ["db"]


def test_copy_untracked_files_skips_missing(tmp_path: Path) -> None:
    source, worktree = tmp_path / "src", tmp_path / "wt"
    source.mkdir()
    worktree.mkdir()
    (source / ".env").write_text("X=1", encoding="utf-8")
    copy_untracked_files(source, worktree, [".env", "absent"])
    assert (worktree / ".env").read_text(encoding="utf-8") == "X=1"
    assert not (worktree / "absent").exists()


def test_detect_checks_prefers_pytest(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    assert detect_checks(tmp_path)[0].name == "pytest"
    assert detect_checks(tmp_path / "empty") == []


def test_a_sibling_dir_is_linked_beside_the_worktree_and_removing_the_link_spares_the_real_folder(tmp_path: Path) -> None:
    projects = tmp_path / "projects"
    (projects / "infra" / "zt-common").mkdir(parents=True)
    (projects / "infra" / "zt-common" / "pyproject.toml").write_text("[project]", encoding="utf-8")
    repo = projects / "app"
    repo.mkdir()
    worktree = tmp_path / "work" / "wt"
    worktree.mkdir(parents=True)

    links = link_sibling_dirs(repo, worktree, ["infra"])

    assert [link.name for link in links] == ["infra"]
    # What the project's "../infra/zt-common" relative dependency needs to resolve:
    assert (worktree / ".." / "infra" / "zt-common" / "pyproject.toml").read_text(encoding="utf-8") == "[project]"
    assert link_sibling_dirs(repo, worktree, ["infra"]) == []  # already there: left alone

    remove_links(links)

    assert not (tmp_path / "work" / "infra").exists()
    assert (projects / "infra" / "zt-common" / "pyproject.toml").exists()  # the real folder is untouched


def test_a_missing_sibling_dir_is_skipped_with_a_warning(tmp_path: Path) -> None:
    repo = tmp_path / "projects" / "app"
    repo.mkdir(parents=True)
    worktree = tmp_path / "work" / "wt"
    worktree.mkdir(parents=True)
    assert link_sibling_dirs(repo, worktree, ["nope"]) == []


@pytest.mark.parametrize("bad", ["../infra", "a/b", "..", "."])
def test_sibling_dirs_must_be_plain_folder_names(bad: str) -> None:
    with pytest.raises(ValueError, match="plain folder names"):
        ProjectConfig(sibling_dirs=[bad])
