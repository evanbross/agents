# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
import logging
from collections.abc import Callable

import pytest

from repo_reviews import caddy_route
from repo_reviews.network import CADDY_NAME, PORT, is_trusted_host


class _Recorder:
    def __init__(self, registered: bool) -> None:
        self.registered = registered
        self.registers: list[tuple[str, int]] = []
        self.deregisters: list[str] = []

    def register(self, name: str, port: int) -> bool:
        self.registers.append((name, port))
        return self.registered

    def deregister(self, name: str) -> None:
        self.deregisters.append(name)


@pytest.fixture
def no_atexit(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Callable[..., object], tuple[object, ...]]]:
    """Capture what would run at interpreter exit instead of registering it for real."""
    registered: list[tuple[Callable[..., object], tuple[object, ...]]] = []
    monkeypatch.setattr(caddy_route.atexit, "register", lambda fn, *args: registered.append((fn, args)))
    return registered


def test_a_reachable_caddy_gets_the_route_and_cleanup_is_ordered(monkeypatch: pytest.MonkeyPatch, no_atexit: list[tuple[Callable[..., object], tuple[object, ...]]]) -> None:
    recorder = _Recorder(registered=True)
    monkeypatch.setattr(caddy_route, "caddy_registry", recorder)
    monkeypatch.setattr(caddy_route, "RouteReconciler", lambda ids, fn: _FakeReconciler(ids, fn))

    assert caddy_route.publish_gui_route() is True
    assert recorder.registers == [(CADDY_NAME, PORT)]
    # atexit is last-in-first-out: deregister was queued first, so it runs after the reconciler stops.
    assert [getattr(fn, "__name__", "") for fn, _ in no_atexit] == ["deregister", "stop"]


def test_an_unreachable_caddy_warns_with_the_direct_address_and_keeps_the_reconciler(
    monkeypatch: pytest.MonkeyPatch, no_atexit: list[tuple[Callable[..., object], tuple[object, ...]]], caplog: pytest.LogCaptureFixture
) -> None:
    recorder = _Recorder(registered=False)
    monkeypatch.setattr(caddy_route, "caddy_registry", recorder)
    fake = _FakeReconciler([], lambda: None)
    monkeypatch.setattr(caddy_route, "RouteReconciler", lambda ids, fn: fake)

    with caplog.at_level(logging.WARNING, logger="repo_review"):
        assert caddy_route.publish_gui_route() is False

    assert fake.started  # it adds the route later if Caddy comes up
    assert f"http://127.0.0.1:{PORT}" in caplog.text


class _FakeReconciler:
    def __init__(self, route_ids: list[str], register: object) -> None:
        self.route_ids = route_ids
        self.started = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        return None


@pytest.mark.parametrize("host", [None, "", "evil.example", "localhost.evil.example"])
def test_missing_and_foreign_hosts_are_not_trusted(host: str | None) -> None:
    assert is_trusted_host(host) is False
