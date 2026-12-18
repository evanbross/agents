# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
import json
from pathlib import Path
from xml.etree import ElementTree

import pytest
from flask.testing import FlaskClient

from repo_reviews.api import create_app
from repo_reviews.origin import is_trusted_api_write_origin
from repo_reviews.resolver import ResolveError, Resolver
from repo_reviews.store import ResolutionMode

RUN_ID = "20261217_010000"


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    finding = {"severity": "high", "file": "m.py", "line": 2, "issue": "Division by zero", "rationale": "r"}
    record = {
        "head_sha": "abc12345", "checks_skipped_reason": "", "agent_error": "", "findings": [finding],
        "checks": [{"name": "pytest", "exit_code": 1, "duration_seconds": 2.0, "output_file": "pytest.txt"}],
        "triage": {"triaged": [{"finding": finding, "verdict": "confirmed", "evidence": "e", "suggested_fix": "f"}]},
    }
    repo_dir = tmp_path / "runs" / RUN_ID / "demo"
    (repo_dir / "checks").mkdir(parents=True)
    (repo_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    (repo_dir / "SUMMARY.md").write_text("# demo", encoding="utf-8")
    (repo_dir / "checks" / "pytest.txt").write_text("FAILED test_x", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    return create_app(tmp_path / "runs", tmp_path / "reviews.db").test_client()


def test_runs_and_run_detail(client: FlaskClient) -> None:
    [run] = client.get("/api/runs").get_json()
    assert run == {"id": RUN_ID, "repoCount": 1, "failedCheckCount": 1}
    detail = client.get(f"/api/runs/{RUN_ID}").get_json()
    assert detail["repos"][0]["checks"][0]["name"] == "pytest"
    assert client.get("/api/runs/nope").status_code == 404


def test_issue_status_update_roundtrip(client: FlaskClient) -> None:
    [issue] = client.get("/api/issues").get_json()
    response = client.patch(f"/api/issues/{issue['id']}", json={"status": "in_progress"})
    assert response.status_code == 200
    assert client.get("/api/issues?status=in_progress").get_json()[0]["id"] == issue["id"]
    assert client.get("/api/issues?status=open").get_json() == []


def test_bad_status_and_unknown_issue(client: FlaskClient) -> None:
    client.get("/api/issues")
    assert client.patch("/api/issues/1", json={"status": "bogus"}).status_code == 400
    assert client.patch("/api/issues/999", json={"status": "fixed"}).status_code == 404
    assert client.get("/api/issues?status=bogus").status_code == 400


def test_cross_origin_write_is_rejected(client: FlaskClient) -> None:
    client.get("/api/issues")
    response = client.patch("/api/issues/1", json={"status": "fixed"}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    allowed = client.patch("/api/issues/1", json={"status": "fixed"}, headers={"Origin": "http://localhost:5173"})
    assert allowed.status_code == 200


def test_check_output_served_and_confined(client: FlaskClient, tmp_path: Path) -> None:
    client.get("/api/runs")
    assert client.get("/api/checks/1/output").get_data(as_text=True) == "FAILED test_x"
    assert client.get("/api/checks/999/output").status_code == 404


def test_origin_helper() -> None:
    assert is_trusted_api_write_origin(None, "http://a", [])
    assert is_trusted_api_write_origin("http://a/path", "http://a", [])
    assert not is_trusted_api_write_origin("http://b", "http://a", ["http://c"])


def test_output_file_escaping_the_runs_dir_is_refused(tmp_path: Path) -> None:
    finding = {"severity": "low", "file": "m.py", "line": 1, "issue": "x", "rationale": "r"}
    record = {
        "head_sha": "abc12345", "checks_skipped_reason": "", "agent_error": "", "findings": [finding],
        "checks": [{"name": "evil", "exit_code": 1, "duration_seconds": 1.0, "output_file": "../../../../secret.txt"}],
        "triage": None,
    }
    repo_dir = tmp_path / "runs" / RUN_ID / "demo"
    repo_dir.mkdir(parents=True)
    (repo_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    test_client = create_app(tmp_path / "runs", tmp_path / "reviews.db").test_client()
    test_client.get("/api/runs")
    response = test_client.get("/api/checks/1/output")
    assert response.status_code == 404
    assert "nope" not in response.get_data(as_text=True)


def test_built_ui_is_served_and_assets_cannot_escape(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<div id=root></div>", encoding="utf-8")
    (dist / "assets" / "a.js").write_text("1", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    ui_client = create_app(tmp_path / "runs", tmp_path / "reviews.db", dist).test_client()
    assert "root" in ui_client.get("/").get_data(as_text=True)
    assert ui_client.get("/assets/a.js").status_code == 200
    assert ui_client.get("/assets/../../secret.txt").status_code == 404


def test_the_tab_icon_is_linked_exists_is_valid_svg_and_is_served(tmp_path: Path) -> None:
    """index.html's <link>, the file Vite copies from ui/public, and the server route must agree."""
    ui_source = Path(__file__).resolve().parents[1] / "ui"
    assert 'rel="icon"' in (ui_source / "index.html").read_text(encoding="utf-8")
    assert 'href="/favicon.svg"' in (ui_source / "index.html").read_text(encoding="utf-8")
    favicon = ui_source / "public" / "favicon.svg"
    assert ElementTree.parse(favicon).getroot().tag == "{http://www.w3.org/2000/svg}svg"

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<div id=root></div>", encoding="utf-8")
    (dist / "favicon.svg").write_bytes(favicon.read_bytes())
    response = create_app(tmp_path / "runs", tmp_path / "reviews.db", dist).test_client().get("/favicon.svg")
    assert response.status_code == 200 and response.mimetype == "image/svg+xml"
    assert b"<svg" in response.data  # the icon, not the index.html fallback


class _StubResolver(Resolver):
    """Resolver whose start() skips git and the agent: the API's own mapping is what's under test."""

    def __init__(self, tmp_path: Path, outcome: ResolveError | int) -> None:
        super().__init__(tmp_path, tmp_path / "work", tmp_path / "resolutions", tmp_path / "reviews.db")
        self._outcome = outcome

    def start(self, issue_id: int, mode: ResolutionMode) -> int:
        if isinstance(self._outcome, ResolveError):
            raise self._outcome
        return self._outcome

    def approve(self, resolution_id: int) -> None:
        if isinstance(self._outcome, ResolveError):
            raise self._outcome

    def reject(self, resolution_id: int) -> None:
        if isinstance(self._outcome, ResolveError):
            raise self._outcome


def _client_with_resolver(tmp_path: Path, client_fixture: FlaskClient, outcome: ResolveError | int) -> FlaskClient:
    client_fixture.get("/api/runs")  # ingest the fixture run so issue 1 exists
    return create_app(tmp_path / "runs", tmp_path / "reviews.db", None, _StubResolver(tmp_path, outcome)).test_client()


def test_resolve_returns_202_with_the_resolution_id(client: FlaskClient, tmp_path: Path) -> None:
    resolving = _client_with_resolver(tmp_path, client, 7)
    response = resolving.post("/api/issues/1/resolve", json={"mode": "agent"})
    assert response.status_code == 202
    assert response.get_json() == {"resolutionId": 7}


@pytest.mark.parametrize(
    ("message", "status"),
    [("Issue not found", 404), ("This issue already has a resolution running", 409), ("Could not start the resolution: OSError", 502)],
)
def test_resolve_errors_map_to_status_codes(client: FlaskClient, tmp_path: Path, message: str, status: int) -> None:
    resolving = _client_with_resolver(tmp_path, client, ResolveError(message))
    assert resolving.post("/api/issues/1/resolve", json={"mode": "agent"}).status_code == status


def test_resolve_rejects_a_bad_mode_and_a_cross_origin_post(client: FlaskClient, tmp_path: Path) -> None:
    resolving = _client_with_resolver(tmp_path, client, 7)
    assert resolving.post("/api/issues/1/resolve", json={"mode": "shell"}).status_code == 400
    evil = resolving.post("/api/issues/1/resolve", json={"mode": "agent"}, headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403


def test_resolving_is_reported_unavailable_without_a_resolver(client: FlaskClient) -> None:
    assert client.post("/api/issues/1/resolve", json={"mode": "agent"}).status_code == 501
    assert client.get("/api/resolutions/1/transcript").status_code == 501


def test_unknown_resolution_and_idle_cancel(client: FlaskClient, tmp_path: Path) -> None:
    resolving = _client_with_resolver(tmp_path, client, 7)
    assert resolving.get("/api/resolutions/99").status_code == 404
    assert resolving.get("/api/resolutions/99/diff").status_code == 404
    assert resolving.post("/api/resolutions/99/cancel").status_code == 409
    assert resolving.get("/api/resolutions/99/transcript").get_json() == {"events": [], "next": 0}


@pytest.mark.parametrize(
    "host", ["localhost", "localhost:5055", "127.0.0.1:5055", "repo-reviews.localhost", "[::1]:5055"]
)
def test_the_names_this_server_is_reached_by_are_trusted(client: FlaskClient, host: str) -> None:
    assert client.get("/api/runs", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:5055", "127.0.0.1.evil.example", "repo-reviews.localhost.evil.example"])
def test_a_dns_rebinding_host_is_refused_even_when_its_origin_matches(client: FlaskClient, host: str) -> None:
    """The attack: evil.example is re-pointed at 127.0.0.1, so its page's Origin equals its Host and
    the same-origin check alone would pass. The Host allowlist is what stops it."""
    assert client.get("/api/runs", headers={"Host": host}).status_code == 421
    write = client.post("/api/issues/1/resolve", json={"mode": "agent"}, headers={"Host": host, "Origin": f"http://{host}"})
    assert write.status_code == 421


def test_approve_and_reject_succeed_and_map_errors(client: FlaskClient, tmp_path: Path) -> None:
    ok = _client_with_resolver(tmp_path, client, 7)
    assert ok.post("/api/resolutions/7/approve").get_json() == {"id": 7, "state": "checking"}
    assert ok.post("/api/resolutions/7/reject").get_json() == {"id": 7, "state": "rejected"}

    stale = _client_with_resolver(tmp_path, client, ResolveError("This resolution is not waiting for approval"))
    assert stale.post("/api/resolutions/7/approve").status_code == 409
    missing = _client_with_resolver(tmp_path, client, ResolveError("Resolution not found"))
    assert missing.post("/api/resolutions/7/reject").status_code == 404


def test_approving_is_a_write_so_it_is_origin_and_host_guarded(client: FlaskClient, tmp_path: Path) -> None:
    ok = _client_with_resolver(tmp_path, client, 7)
    assert ok.post("/api/resolutions/7/approve", headers={"Origin": "https://evil.example"}).status_code == 403
    assert ok.post("/api/resolutions/7/approve", headers={"Host": "evil.example"}).status_code == 421
    assert client.post("/api/resolutions/7/approve").status_code == 501  # no resolver on this server
