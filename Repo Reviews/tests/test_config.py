# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
from pathlib import Path

import pytest

from repo_reviews.config import ConfigError, load_project_config, load_repos_file


def test_missing_project_config_gives_defaults(tmp_path: Path) -> None:
    config = load_project_config(tmp_path)
    assert config.base_branch is None
    assert config.checks == []


def test_project_config_parses_checks(tmp_path: Path) -> None:
    (tmp_path / ".repo-review.toml").write_text(
        'base_branch = "main"\ncopy_files = [".env"]\n'
        '[[checks]]\nname = "pytest"\ncommand = ["uv", "run", "pytest", "-q"]\n',
        encoding="utf-8",
    )
    config = load_project_config(tmp_path)
    assert config.base_branch == "main"
    assert config.checks[0].command == ["uv", "run", "pytest", "-q"]
    assert config.checks[0].timeout_seconds == 1800


def test_unknown_key_is_rejected_with_the_file_named(tmp_path: Path) -> None:
    (tmp_path / ".repo-review.toml").write_text("bogus = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="repo-review.toml"):
        load_project_config(tmp_path)


def test_repo_names_load(tmp_path: Path) -> None:
    repos_file = tmp_path / "repos.toml"
    repos_file.write_text('repos = ["a", "b"]\n', encoding="utf-8")
    loaded = load_repos_file(repos_file)
    assert loaded.repos == ["a", "b"]
    assert loaded.scan_base is None
