import uuid
from datetime import datetime, timedelta

from flask import jsonify, render_template, request
from flask_login import current_user
from sqlalchemy.orm import joinedload, undefer

from app.blueprints.deployment_runs import deployment_runs_bp
from app.blueprints.deployment_runs.describe import FAILED_STATUSES, VERBS, by_day, describe_runs, sentence
from app.extensions import db
from app.models import DeploymentExecution, DeploymentManifest, DeploymentRun, DeploymentServer, User
from app.services.deployment.worker import get_engine_status, get_run_progress
from app.utils.decorators import permission_required

PER_PAGE = 20
LOG_TAIL_LINES = 100


def _parse_uuid(value):
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError):
        return None


def _parse_date(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except (TypeError, ValueError):
        return None


def _log_tail(log_text, max_lines=LOG_TAIL_LINES):
    if not log_text:
        return ""
    return "\n".join(log_text.splitlines()[-max_lines:])


def _live():
    """What the deploy worker is doing now, plus a snapshot of everything that
    changes these pages: js/history-live.js polls it and refreshes on a change."""
    engine_status = get_engine_status()
    running, queued = engine_status["running"], engine_status["queued"]
    newest = db.session.query(DeploymentRun.id, DeploymentRun.status).order_by(DeploymentRun.created_at.desc()).first()
    text, log = "Nothing is deploying.", ""
    if running is not None:
        progress = get_run_progress(running.run_id)
        text = f"{VERBS.get(running.run.action, VERBS['deploy'])[1]} {running.manifest_label} on {running.server_label}"
        if progress["total"] > 1:
            text += f", {progress['finished']} of {progress['total']} done"
        log = _log_tail(running.log)
    if queued:
        text += f" {len(queued)} waiting." if running is None else f", {len(queued)} more waiting"
    return {
        "busy": running is not None,
        "text": text,
        "log": log,
        "snapshot": "|".join([str(running and running.id), str(len(queued)), *(str(v) for v in newest or ())]),
    }


WHEN_CHOICES = (("", "Any time"), ("7", "Last 7 days"), ("30", "Last 30 days"), ("dates", "Pick dates"))


@deployment_runs_bp.route("/")
@permission_required("deployment_run.view")
def index():
    query = DeploymentRun.query

    status = request.args.get("status") or ""
    if status == "failed":
        query = query.filter(DeploymentRun.status.in_(FAILED_STATUSES))
    elif status:
        query = query.filter(DeploymentRun.status == status)

    search = (request.args.get("q") or "").strip()
    manifest_id = _parse_uuid(request.args.get("manifest_id"))
    server_id = _parse_uuid(request.args.get("server_id"))
    executions = db.session.query(DeploymentExecution.run_id)
    if manifest_id:
        query = query.filter(DeploymentRun.id.in_(executions.filter(DeploymentExecution.manifest_id == manifest_id)))
    if server_id:
        query = query.filter(DeploymentRun.id.in_(executions.filter(DeploymentExecution.server_id == server_id)))
    if search:
        matching = executions.outerjoin(DeploymentManifest, DeploymentExecution.manifest_id == DeploymentManifest.id).filter(
            db.or_(
                DeploymentManifest.name.icontains(search, autoescape=True),
                DeploymentExecution.manifest_name.icontains(search, autoescape=True),
                DeploymentExecution.resolved_version_string.icontains(search, autoescape=True),
            )
        )
        people = db.session.query(User.id).filter(User.username.icontains(search, autoescape=True))
        query = query.filter(
            db.or_(
                DeploymentRun.id.in_(matching),
                DeploymentRun.group_name.icontains(search, autoescape=True),
                DeploymentRun.triggered_by.in_(people),
            )
        )

    date_from = request.args.get("date_from") or ""
    date_to = request.args.get("date_to") or ""
    when = request.args.get("when") or ("dates" if date_from or date_to else "")
    if when in ("7", "30"):
        date_from = date_to = ""
        query = query.filter(DeploymentRun.created_at >= datetime.utcnow() - timedelta(days=int(when)))
    parsed_from = _parse_date(date_from)
    if parsed_from:
        query = query.filter(DeploymentRun.created_at >= parsed_from)
    parsed_to = _parse_date(date_to)
    if parsed_to:
        query = query.filter(DeploymentRun.created_at < parsed_to + timedelta(days=1))

    pagination = (
        query.options(joinedload(DeploymentRun.triggerer))
        .order_by(DeploymentRun.created_at.desc())
        .paginate(page=request.args.get("page", 1, type=int), per_page=PER_PAGE, error_out=False)
    )
    filters = {
        "q": search, "status": status, "manifest_id": request.args.get("manifest_id") or "",
        "server_id": request.args.get("server_id") or "", "when": when, "date_from": date_from, "date_to": date_to,
    }
    filters = {name: value for name, value in filters.items() if value}
    return render_template(
        "deployment_runs/list.html",
        pagination=pagination,
        days=by_day(describe_runs(pagination.items, current_user)),
        live=_live(),
        servers=DeploymentServer.query.order_by(DeploymentServer.name).all(),
        when_choices=WHEN_CHOICES,
        filters=filters,
    )


@deployment_runs_bp.route("/<uuid:run_id>")
@permission_required("deployment_run.view")
def detail(run_id):
    run = DeploymentRun.query.get_or_404(run_id)
    executions = (
        DeploymentExecution.query.filter_by(run_id=run.id)
        .options(undefer(DeploymentExecution.log))
        .order_by(DeploymentExecution.created_at.asc())
        .all()
    )
    return render_template(
        "deployment_runs/detail.html",
        run=run,
        executions=executions,
        log_tails={e.id: _log_tail(e.log) for e in executions},
        title=sentence(describe_runs([run], current_user)[0]),
        check_manifest_ids=_checkable_manifest_ids(run, executions),
    )


def _checkable_manifest_ids(run, executions):
    """Manifests this run put on a server (and that still exist): what its
    "Check pods" button checks. A deploy doesn't wait for pods itself."""
    if run.action not in ("deploy", "restart"):
        return []
    return list(dict.fromkeys(
        str(e.manifest_id) for e in executions if e.status == "success" and e.manifest_id is not None
    ))


@deployment_runs_bp.route("/status")
@permission_required("deployment_run.view")
def status():
    engine_status = get_engine_status()
    running = engine_status["running"]

    running_payload = None
    if running is not None:
        running_payload = {
            "id": str(running.id),
            "manifest": running.manifest_label,
            "server": running.server_label,
            "run_id": str(running.run_id),
            "log_tail": _log_tail(running.log),
            "progress": get_run_progress(running.run_id),
        }

    queue = [
        {
            "id": str(execution.id),
            "manifest": execution.manifest_label,
            "server": execution.server_label,
            "run_id": str(execution.run_id),
            "position": index + 1,
        }
        for index, execution in enumerate(engine_status["queued"])
    ]

    return jsonify({**_live(), "running": running_payload, "queue": queue})
