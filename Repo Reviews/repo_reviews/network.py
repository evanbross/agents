# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Where the review GUI listens and which names may reach it. One definition for the server,
the API's host guard and the Caddy registration, so they cannot drift apart."""

from urllib.parse import urlsplit

HOST = "127.0.0.1"  # loopback only: the UI can launch agents, so it must not be network-reachable
PORT = 5055
CADDY_NAME = "repo-reviews"  # the dev Caddy serves http://repo-reviews.localhost

# Hostnames a request may be addressed to. Anything else (a DNS-rebinding page pointing its own
# domain at 127.0.0.1) is refused: its Origin would equal its Host, so the origin check alone
# would wave it through.
TRUSTED_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "[::1]", f"{CADDY_NAME}.localhost"})


def is_trusted_host(host_header: str | None) -> bool:
    """True when a Host header names this server. The port is ignored: Caddy serves port 80
    while the direct address carries :."""
    if not host_header:
        return False
    return urlsplit(f"//{host_header}").hostname in {name.strip("[]") for name in TRUSTED_HOSTNAMES}
