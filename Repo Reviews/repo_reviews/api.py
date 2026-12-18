# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
"""Flask API behind the review GUI. Built by a factory so tests never touch real files."""

import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from flask import (
    Blueprint,
    Flask,
    Response,
    current_app,
    jsonify,
    request,
    send_from_directory,
)
from pydantic import BaseModel, ConfigDict, ValidationError

from repo_reviews.ingest import ingest_new_runs
from repo_reviews.network import is_trusted_host
from repo_reviews.origin import is_trusted_api_write_origin
from repo_reviews.resolver import ResolveError, Resolver
from repo_reviews.store import IssueStatus, ResolutionMode, ReviewStore, connect

log = logging.getLogger("repo_review")

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
DEV_UI_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]  # Vite dev server

review_bp = Blueprint("review", __name__)


class ResolveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: ResolutionMode


class StatusBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: IssueStatus


# ai: claude-sonnet-5-5 | 2026-12-17
def create_app(runs_dir: Path, db_path: Path, ui_dir: Path | None = None, resolver: Resolver | None = None) -> Flask:
    # static_folder=None: Flask's built-in static route would shadow the catch-all below.
    app = Flask(__name__, static_folder=None)
    app.config["RUNS_DIR"] = runs_dir
    app.config["DB_PATH"] = db_path
    app.config["RESOLVER"] = resolver

    @app.before_request
    def reject_untrusted_host() -> tuple[Response, int] | None:
        # Every method, reads included: a DNS-rebinding page can read issues and transcripts too.
        if not is_trusted_host(request.host):
            return jsonify({"error": "Untrusted host"}), 421
        return None

    @app.before_request
    def reject_cross_origin_writes() -> tuple[Response, int] | None:
        if not request.path.startswith("/api/") or request.method not in UNSAFE_METHODS:
            return None
        source = request.headers.get("Origin") or request.headers.get("Referer")
        if not is_trusted_api_write_origin(source, f"{request.scheme}://{request.host}", DEV_UI_ORIGINS):
            return jsonify({"error": "Cross-origin request rejected"}), 403
        return None

    app.register_blueprint(review_bp, url_prefix="/api")

    if ui_dir is not None:
        @app.get("/")
        def serve_index() -> Response:
            return send_from_directory(ui_dir, "index.html")

        @app.get("/favicon.svg")
        def serve_favicon() -> Response:
            return send_from_directory(ui_dir, "favicon.svg")

        @app.get("/assets/<path:filename>")
        def serve_asset(filename: str) -> Response:
            return send_from_directory(ui_dir / "assets", filename)

    return app


@contextmanager
def _store(refresh: bool = False) -> Iterator[ReviewStore]:
    conn: sqlite3.Connection = connect(current_app.config["DB_PATH"])
    try:
        if refresh:
            ingest_new_runs(current_app.config["RUNS_DIR"], conn)
        yield ReviewStore(conn)
        conn.commit()
    finally:
        conn.close()


@review_bp.get("/runs")
def list_runs() -> Response:
    with _store(refresh=True) as store:
        return jsonify([
            {"id": row["run_id"], "repoCount": row["run_repo_count"], "failedCheckCount": row["run_failed_check_count"]}
            for row in store.list_runs()
        ])


@review_bp.get("/runs/<run_id>")
def get_run(run_id: str) -> tuple[Response, int] | Response:
    with _store(refresh=True) as store:
        repo_runs = store.list_repo_runs(run_id)
        if not repo_runs:
            return jsonify({"error": "Run not found"}), 404
        return jsonify({
            "id": run_id,
            "repos": [
                {
                    "repo": row["rrn_repo"], "headSha": row["rrn_head_sha"],
                    "skippedReason": row["rrn_skipped_reason"], "agentError": row["rrn_agent_error"],
                    "summaryMd": row["rrn_summary_md"],
                    "checks": [
                        {"id": chk["chk_id"], "name": chk["chk_name"], "exitCode": chk["chk_exit_code"],
                         "durationSeconds": chk["chk_duration_seconds"], "note": chk["chk_note"]}
                        for chk in store.list_checks(row["rrn_id"])
                    ],
                }
                for row in repo_runs
            ],
        })


@review_bp.get("/issues")
def list_issues() -> tuple[Response, int] | Response:
    raw_status = request.args.get("status")
    try:
        status = IssueStatus(raw_status) if raw_status else None
    except ValueError:
        return jsonify({"error": "Unknown status"}), 400
    with _store(refresh=True) as store:
        return jsonify([
            {
                "id": row["iss_id"], "repo": row["iss_repo"], "severity": row["iss_severity"],
                "file": row["iss_file"], "line": row["iss_line"], "text": row["iss_text"],
                "rationale": row["iss_rationale"], "verdict": row["iss_verdict"],
                "evidence": row["iss_evidence"], "suggestedFix": row["iss_suggested_fix"],
                "status": row["iss_status"], "firstRunId": row["iss_first_run_id"],
                "lastRunId": row["iss_last_run_id"],
            }
            for row in store.list_issues(request.args.get("repo"), status)
        ])


@review_bp.patch("/issues/<int:issue_id>")
def update_issue(issue_id: int) -> tuple[Response, int] | Response:
    try:
        body = StatusBody.model_validate(request.get_json(silent=True) or {})
    except ValidationError:
        return jsonify({"error": "Body must be {\"status\": open|in_progress|fixed|dismissed}"}), 400
    with _store() as store:
        if not store.set_issue_status(issue_id, body.status):
            return jsonify({"error": "Issue not found"}), 404
    return jsonify({"id": issue_id, "status": body.status.value})


@review_bp.get("/checks/<int:check_id>/output")
def get_check_output(check_id: int) -> tuple[Response, int] | Response:
    with _store() as store:
        check = store.get_check(check_id)
    if check is None:
        return jsonify({"error": "Check not found"}), 404
    runs_dir: Path = current_app.config["RUNS_DIR"].resolve()
    path = (runs_dir / check["rrn_run_id"] / check["rrn_repo"] / "checks" / check["chk_output_file"]).resolve()
    if not path.is_relative_to(runs_dir) or not path.is_file():
        return jsonify({"error": "Output file not available"}), 404
    return Response(path.read_text(encoding="utf-8", errors="replace"), mimetype="text/plain")


def _resolution_json(row: sqlite3.Row) -> dict[str, object]:
    return {
        "id": row["rsl_id"], "issueId": row["rsl_iss_id"], "mode": row["rsl_mode"], "state": row["rsl_state"],
        "branch": row["rsl_branch"], "worktree": row["rsl_worktree"], "baseSha": row["rsl_base_sha"],
        "commitSha": row["rsl_commit_sha"], "model": row["rsl_model"], "error": row["rsl_error"],
        "checks": json.loads(row["rsl_checks_json"]), "startedAt": row["rsl_started_at"],
        "finishedAt": row["rsl_finished_at"],
    }


def _resolver() -> Resolver | None:
    resolver: Resolver | None = current_app.config["RESOLVER"]
    return resolver


@review_bp.post("/issues/<int:issue_id>/resolve")
def resolve_issue(issue_id: int) -> tuple[Response, int]:
    resolver = _resolver()
    if resolver is None:
        return jsonify({"error": "Resolving is not enabled on this server"}), 501
    try:
        body = ResolveBody.model_validate(request.get_json(silent=True) or {})
    except ValidationError:
        return jsonify({"error": "Body must be {\"mode\": agent|interactive}"}), 400
    try:
        resolution_id = resolver.start(issue_id, body.mode)
    except ResolveError as exc:
        status = 404 if str(exc) == "Issue not found" else 409 if "already has" in str(exc) else 502
        return jsonify({"error": str(exc)}), status
    return jsonify({"resolutionId": resolution_id}), 202


@review_bp.get("/issues/<int:issue_id>/resolutions")
def list_resolutions(issue_id: int) -> Response:
    with _store() as store:
        return jsonify([_resolution_json(row) for row in store.list_resolutions(issue_id)])


@review_bp.get("/resolutions/<int:resolution_id>")
def get_resolution(resolution_id: int) -> tuple[Response, int] | Response:
    with _store() as store:
        row = store.get_resolution(resolution_id)
    if row is None:
        return jsonify({"error": "Resolution not found"}), 404
    return jsonify(_resolution_json(row))


@review_bp.get("/resolutions/<int:resolution_id>/transcript")
def get_transcript(resolution_id: int) -> tuple[Response, int] | Response:
    resolver = _resolver()
    if resolver is None:
        return jsonify({"error": "Resolving is not enabled on this server"}), 501
    after = max(request.args.get("after", default=0, type=int), 0)
    events, next_index = resolver.transcript(resolution_id, after)
    return jsonify({"events": events, "next": next_index})


@review_bp.get("/resolutions/<int:resolution_id>/diff")
def get_resolution_diff(resolution_id: int) -> tuple[Response, int] | Response:
    resolver = _resolver()
    if resolver is None:
        return jsonify({"error": "Resolving is not enabled on this server"}), 501
    diff = resolver.diff(resolution_id)
    if diff is None:
        return jsonify({"error": "No committed change to show yet"}), 404
    return Response(diff, mimetype="text/plain")


def _decide_resolution(resolution_id: int, action: Literal["approve", "reject"]) -> tuple[Response, int] | Response:
    resolver = _resolver()
    if resolver is None:
        return jsonify({"error": "Resolving is not enabled on this server"}), 501
    try:
        if action == "approve":
            resolver.approve(resolution_id)
        else:
            resolver.reject(resolution_id)
    except ResolveError as exc:
        return jsonify({"error": str(exc)}), 404 if str(exc) == "Resolution not found" else 409
    return jsonify({"id": resolution_id, "state": "checking" if action == "approve" else "rejected"})


@review_bp.post("/resolutions/<int:resolution_id>/approve")
def approve_resolution(resolution_id: int) -> tuple[Response, int] | Response:
    return _decide_resolution(resolution_id, "approve")


@review_bp.post("/resolutions/<int:resolution_id>/reject")
def reject_resolution(resolution_id: int) -> tuple[Response, int] | Response:
    return _decide_resolution(resolution_id, "reject")


@review_bp.post("/resolutions/<int:resolution_id>/cancel")
def cancel_resolution(resolution_id: int) -> tuple[Response, int] | Response:
    resolver = _resolver()
    if resolver is None:
        return jsonify({"error": "Resolving is not enabled on this server"}), 501
    if not resolver.cancel(resolution_id):
        return jsonify({"error": "That resolution is not running"}), 409
    return jsonify({"id": resolution_id, "cancelling": True})
