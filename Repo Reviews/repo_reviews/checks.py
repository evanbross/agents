# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Deterministic checks (tests, linters): plain subprocesses, never an LLM."""

import logging
import shutil
import subprocess
import time
from pathlib import Path

from repo_reviews.config import CommandSpec, ProjectConfig
from repo_reviews.models import CheckResult
from repo_reviews.shell import run

log = logging.getLogger("repo_review")


def copy_untracked_files(source_repo: Path, worktree: Path, relative_paths: list[str]) -> None:
    """Copy files git does not track (e.g. .env) into the throwaway worktree."""
    for relative in relative_paths:
        source = source_repo / relative
        if not source.is_file():
            log.warning("copy_files entry %s not found in %s; skipping.", relative, source_repo)
            continue
        destination = worktree / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def detect_checks(worktree: Path) -> list[CommandSpec]:
    """Fallback for projects without a .repo-review.toml: pytest or `npm test`."""
    if (worktree / "pyproject.toml").exists() or (worktree / "pytest.ini").exists():
        return [CommandSpec(name="pytest", command=["uv", "run", "pytest", "-q"])]
    package_json = worktree / "package.json"
    if package_json.exists() and '"test"' in package_json.read_text(encoding="utf-8"):
        return [CommandSpec(name="npm test", command=["npm", "test"])]
    return []


def failed_prerequisites(config: ProjectConfig, cwd: Path) -> list[str]:
    """Names of prerequisites that fail; a non-empty result means the checks are skipped."""
    failed: list[str] = []
    for spec in config.prerequisites:
        try:
            result = run(spec.command, cwd=cwd, check=False, timeout=spec.timeout_seconds)
        except (subprocess.TimeoutExpired, FileNotFoundError):
            failed.append(spec.name)
            continue
        if result.returncode != 0:
            failed.append(spec.name)
    return failed


def run_checks(specs: list[CommandSpec], worktree: Path, output_dir: Path) -> list[CheckResult]:
    """Run every check even when an earlier one fails: the morning report wants all of them."""
    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[CheckResult] = []
    for spec in specs:
        log.info("Running check '%s': %s", spec.name, " ".join(spec.command))
        started = time.monotonic()
        output_path = output_dir / f"{_slug(spec.name)}.txt"
        exit_code: int | None
        note = ""
        try:
            completed = run(spec.command, cwd=worktree, check=False, timeout=spec.timeout_seconds)
            exit_code = completed.returncode
            output_path.write_text(
                f"$ {' '.join(spec.command)}\n\n{completed.stdout}\n{completed.stderr}", encoding="utf-8"
            )
        except subprocess.TimeoutExpired:
            exit_code, note = None, f"timed out after {spec.timeout_seconds}s"
            output_path.write_text(note, encoding="utf-8")
        except FileNotFoundError as exc:
            exit_code, note = None, str(exc)
            output_path.write_text(note, encoding="utf-8")
        results.append(
            CheckResult(
                name=spec.name,
                command=spec.command,
                exit_code=exit_code,
                duration_seconds=round(time.monotonic() - started, 1),
                output_file=output_path.name,
                note=note,
            )
        )
    return results


def _slug(name: str) -> str:
    return "".join(char if char.isalnum() else "_" for char in name.lower())
