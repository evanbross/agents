# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Same-origin check for state-changing API calls (CORS is not CSRF protection)."""

from urllib.parse import urlparse


def is_trusted_api_write_origin(source: str | None, self_origin: str, allowed_origins: list[str]) -> bool:
    """True when a write's Origin/Referer is this server or an allowed dev origin.
    A request carrying neither header (curl, test clients) has nothing forgeable to check."""
    if not source:
        return True
    parsed = urlparse(source)
    return f"{parsed.scheme}://{parsed.netloc}" in {self_origin, *allowed_origins}
