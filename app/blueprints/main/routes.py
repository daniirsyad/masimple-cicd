from datetime import datetime

from flask import render_template
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload, selectinload

from app.blueprints.logs.problems import recent_problems
from app.blueprints.main import main_bp
from app.extensions import db
from app.models import ActivityLog, BuildBatch, DeploymentExecution, ImageBuild, VersionDocumentation
from app.services.build.worker import get_engine_status
from app.services.deployment.releases import app_choices, what_runs
from app.services.deployment.resolver import short_version
from app.services.deployment.worker import get_engine_status as get_deployment_engine_status
from app.services.workflow.worker import awaiting_review_step_runs_for
from app.utils.timezone import to_local

RECENT_LIMIT = 5
RUNNING_APPS = 10  # the latest built
DEPLOY_VERBS = {"stop": "Stopping", "restart": "Restarting"}


def _greeting():
    hour = to_local(datetime.utcnow()).hour
    if 4 <= hour < 12:
        return "Good morning"
    return "Good afternoon" if 12 <= hour < 18 else "Good evening"


def _build_lane():
    """What the build worker is doing now. The Builder is only named to
    someone who may see it."""
    status = get_engine_status()
    running = status["running"]
    title = version = None
    if running is not None:
        builder = running.builder
        title = f"Building {builder.name}" if builder and builder.is_accessible_to(current_user) else "Building an image"
        version = f"{running.batch.version_label} {running.batch.short_version or ''}".strip()
    return {
        "running": running is not None,
        "queued": len(status["queued"]),
        "title": title,
        "detail": version,
        "last_finished": db.session.query(db.func.max(ImageBuild.finished_at)).scalar(),
    }


def _deploy_lane():
    """What the deploy worker is doing now, named like _build_lane."""
    status = get_deployment_engine_status()
    running = status["running"]
    title = server = None
    if running is not None:
        manifest = running.manifest
        name = manifest.name if manifest and manifest.is_accessible_to(current_user) else "an app"
        title = f"{DEPLOY_VERBS.get(running.run.action, 'Deploying')} {name}"
        if running.server and running.server.is_accessible_to(current_user):
            server = f"On {running.server.name}"
    return {
        "running": running is not None,
        "queued": len(status["queued"]),
        "title": title,
        "detail": server,
        "last_finished": db.session.query(db.func.max(DeploymentExecution.finished_at)).scalar(),
    }


def _whats_running():
    """{"servers", "apps"}: the version of each app on each server, only for
    the manifests and servers the viewer may see."""
    apps = app_choices()[:RUNNING_APPS]
    running = what_runs(*(app.id for app in apps))
    servers: dict = {}
    spots: dict = {}
    for part in running.parts:
        if part.server.is_accessible_to(current_user) and part.manifest.is_accessible_to(current_user):
            servers[part.server.id] = part.server.name
            spots.setdefault((part.build.version_id, part.server.id), []).append(part)
    cells = {}
    for key, parts in spots.items():
        # Several images: the newest one's version, and how far behind the oldest is.
        newest = max(parts, key=lambda part: part.build.created_at)
        behind = max(running.behind(part) for part in parts)
        note = f"{behind} behind" if behind else ""
        if behind and any(part.binding is not None and part.binding.pinned_image_build_id for part in parts):
            note = "kept here"
        if any(part.execution.live_status == "missing" for part in parts):
            note = "not found on the cluster"
        cells[key] = {"version": short_version(newest.build.image_tag), "note": note}
    ordered = sorted(servers, key=lambda server_id: servers[server_id])
    return {
        "servers": [servers[server_id] for server_id in ordered],
        "apps": [
            {"id": app.id, "name": app.name, "cells": [cells.get((app.id, server_id)) for server_id in ordered]}
            for app in apps
            if any((app.id, server_id) in cells for server_id in ordered)
        ],
    }


@main_bp.route("/")
@login_required
def index():
    can = current_user.has_permission

    recent_batches = None
    if can("image.view"):
        recent_batches = (
            BuildBatch.query.options(
                joinedload(BuildBatch.requester),
                joinedload(BuildBatch.version),
                selectinload(BuildBatch.documentation).selectinload(VersionDocumentation.objects),
            )
            .order_by(BuildBatch.created_at.desc())
            .limit(RECENT_LIMIT)
            .all()
        )

    recent_logs = None
    problems = []
    if can("logs.view"):
        recent_logs = (
            ActivityLog.query.options(joinedload(ActivityLog.user))
            .order_by(ActivityLog.created_at.desc())
            .limit(RECENT_LIMIT)
            .all()
        )
        problems = recent_problems()

    return render_template(
        "main/index.html",
        greeting=_greeting(),
        awaiting_review_step_runs=awaiting_review_step_runs_for(current_user),
        problems=problems,
        running=_whats_running() if can("image.view") else None,
        build_lane=_build_lane() if can("builder.view") else None,
        deploy_lane=_deploy_lane() if can("deployment_run.view") else None,
        recent_batches=recent_batches,
        recent_logs=recent_logs,
    )
