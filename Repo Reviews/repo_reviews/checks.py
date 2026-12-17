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
import os
import shutil
import subprocess
import sys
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


# ai: claude-sonnet-5-5 | 2026-12-17
def link_sibling_dirs(source_repo: Path, worktree: Path, names: list[str]) -> list[Path]:
    """Make each folder that lives beside *source_repo* also appear beside *worktree*, so a
    relative path dependency (JobHuntAssistant's ../infra/zt-common) still resolves. Returns the
    links this call created; one that already existed is left alone and not returned."""
    created: list[Path] = []
    for name in names:
        target = source_repo.parent / name
        link = worktree.parent / name
        if not target.is_dir():
            log.warning("sibling_dirs entry %s not found beside %s; skipping.", name, source_repo)
            continue
        if link.exists() or link.is_symlink():
            continue
        if sys.platform == "win32":  # a junction needs no admin rights, unlike a symlink
            run(["cmd", "/c", "mklink", "/J", str(link), str(target)], cwd=link.parent)
        else:
            os.symlink(target, link, target_is_directory=True)
        created.append(link)
    return created


# ai: claude-sonnet-5-5 | 2026-12-17
def remove_links(links: list[Path]) -> None:
    """Remove links made by link_sibling_dirs without touching what they point at. Never a
    recursive delete: rmtree on a junction can follow it into the real folder."""
    for link in links:
        if sys.platform == "win32":
            os.rmdir(link)  # removes the junction itself, never its contents
        else:
            link.unlink()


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
