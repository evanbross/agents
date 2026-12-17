# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Configuration: the list of repos to review, plus each project's optional
`.repo-review.toml`. A project with no file still works, using detected defaults."""

import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

PROJECT_CONFIG_NAME = ".repo-review.toml"


class CommandSpec(BaseModel):
    """One named command, used for both prerequisites and checks."""

    model_config = ConfigDict(extra="forbid")

    name: str
    command: list[str]
    timeout_seconds: int = 1800


class ProjectConfig(BaseModel):
    """Per-project settings read from the project's own `.repo-review.toml`."""

    model_config = ConfigDict(extra="forbid")

    base_branch: str | None = None  # None: use whatever origin/HEAD points at
    prerequisites: list[CommandSpec] = []  # e.g. "is Postgres up"; failure skips the checks
    checks: list[CommandSpec] = []  # empty: auto-detect pytest / npm test
    copy_files: list[str] = []  # untracked files the checks need (e.g. ".env")
    sibling_dirs: list[str] = []  # folders beside the repo it reaches by relative path (e.g. "infra" for ../infra)

    @field_validator("sibling_dirs")
    @classmethod
    def _plain_folder_names(cls, names: list[str]) -> list[str]:
        for name in names:
            if not name or name in (".", "..") or Path(name).name != name:
                raise ValueError(f"sibling_dirs entries must be plain folder names, not {name!r}")
        return names


class ReposFile(BaseModel):
    """The agents-side `repos.toml`: directory names relative to the scan base."""

    model_config = ConfigDict(extra="forbid")

    repos: list[str]
    scan_base: str | None = None  # folder holding the repos; default: two levels above the tool's home


class ConfigError(ValueError):
    """A config file exists but is invalid; the message names the file."""


def load_repos_file(repos_file: Path) -> ReposFile:
    return _load_toml_model(repos_file, ReposFile)


def resolve_scan_base(repos_file: ReposFile, home: Path) -> Path:
    """The folder holding the repos: repos.toml's scan_base, else two levels above the tool's home."""
    return Path(repos_file.scan_base) if repos_file.scan_base else home.parents[1]


def load_project_config(repo_dir: Path) -> ProjectConfig:
    config_path = repo_dir / PROJECT_CONFIG_NAME
    if not config_path.exists():
        return ProjectConfig()
    return _load_toml_model(config_path, ProjectConfig)


def _load_toml_model[ModelT: BaseModel](path: Path, model: type[ModelT]) -> ModelT:
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
        return model.model_validate(raw)
    except (tomllib.TOMLDecodeError, ValidationError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
