# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Subprocess helper shared by every pipeline stage."""

import logging
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger("repo_review")


# ai: claude-sonnet-5-5 | 2026-12-17
def resolve_executable(cmd: list[str]) -> list[str]:
    """Replace cmd[0] with its full path. Windows: CreateProcess won't resolve .cmd/.bat
    shims (npm-installed CLIs such as codex) by bare name."""
    executable = shutil.which(cmd[0])
    if executable is None:
        log.error("Executable not found: '%s' is not installed or not on PATH.", cmd[0])
        raise FileNotFoundError(f"'{cmd[0]}' is not installed or not on PATH")
    return [executable, *cmd[1:]]


# ai: claude-sonnet-5-5 | 2026-12-17
def run(
    cmd: list[str],
    cwd: Path,
    check: bool = True,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run *cmd* without ever waiting on stdin, logging the command and its output."""
    cmd = resolve_executable(cmd)
    log.debug("$ %s  (cwd=%s)", " ".join(cmd), cwd)
    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
            stdin=subprocess.DEVNULL,  # an unattended run must never block on a prompt
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        log.error("Command timed out after %ss: %s", timeout, " ".join(cmd))
        raise
    if result.stdout:
        log.debug("stdout: %s", result.stdout.strip())
    if result.stderr:
        log.debug("stderr: %s", result.stderr.strip())
    if check and result.returncode != 0:
        log.error("Command failed (exit %s): %s\n%s", result.returncode, " ".join(cmd), result.stderr.strip())
        raise subprocess.CalledProcessError(result.returncode, cmd, result.stdout, result.stderr)
    return result
