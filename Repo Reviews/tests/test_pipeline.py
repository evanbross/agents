# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
import subprocess
from pathlib import Path

import pytest

from repo_reviews.config import ConfigError
from repo_reviews.pipeline import default_branch


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


def _origin_with_branch(tmp_path: Path, branch: str) -> Path:
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", branch)
    (seed / "f.txt").write_text("x", encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    return seed


def test_a_fresh_clone_uses_origin_head(tmp_path: Path) -> None:
    origin = _origin_with_branch(tmp_path, "trunk")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), "clone")
    assert default_branch(clone) == "trunk"


@pytest.mark.parametrize("branch", ["main", "master"])
def test_a_remote_added_later_has_no_origin_head_so_the_usual_names_are_tried(tmp_path: Path, branch: str) -> None:
    """JobHuntAssistant's shape: origin/HEAD was never set, which used to crash the whole review."""
    origin = _origin_with_branch(tmp_path, branch)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", branch)
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "fetch", "-q", "origin")
    assert default_branch(repo) == branch


def test_an_unrecognisable_default_is_a_clear_config_error(tmp_path: Path) -> None:
    origin = _origin_with_branch(tmp_path, "develop")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "fetch", "-q", "origin")
    with pytest.raises(ConfigError, match="base_branch"):
        default_branch(repo)
