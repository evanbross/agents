# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Publish the review GUI on the dev Caddy as http://repo-reviews.localhost, the way every app
in this workspace does (see ../infra README): register at start, deregister at exit, and a
reconciler that re-registers if Caddy restarts and drops its in-memory routes."""

import atexit
import logging

from zt_common import caddy_registry
from zt_common.caddy_registry import RouteReconciler

from repo_reviews.network import CADDY_NAME, HOST, PORT

log = logging.getLogger("repo_review")


def publish_gui_route(name: str = CADDY_NAME, port: int = PORT) -> bool:
    """Register name.localhost with Caddy. Returns whether Caddy was reachable now; the GUI works
    either way, at the direct address, and the reconciler adds the route if Caddy comes up later."""
    # atexit runs last-in-first-out: the reconciler must stop before the route is removed, or it
    # could add the route back after deregister.
    atexit.register(caddy_registry.deregister, name)
    reconciler = RouteReconciler([f"app-{name}"], lambda: caddy_registry.register(name, port))
    reconciler.start()
    atexit.register(reconciler.stop)
    if caddy_registry.register(name, port):
        log.info("Review GUI: http://%s.localhost", name)
        return True
    log.warning(
        "Caddy registration failed: http://%s.localhost will not work yet. Use http://%s:%d, or start "
        "the infra stack (cd ../infra && docker compose up -d); the route is added when Caddy is back.",
        name, HOST, port,
    )
    return False
