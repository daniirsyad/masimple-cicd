import uuid
from datetime import datetime, timedelta

from flask import render_template, request
from sqlalchemy.orm import joinedload

from app.blueprints.logs import logs_bp
from app.blueprints.logs.problems import recent_problems
from app.models import ActivityLog, ErrorLog, User
from app.utils.decorators import permission_required
from app.utils.system_config import get_system_config

PER_PAGE = 20
PROBLEMS_SHOWN = 50
TRACEBACK_TAIL = 4000


@logs_bp.route("/")
@permission_required("logs.view")
def view_logs():
    query = ActivityLog.query

    user_id = request.args.get("user_id") or ""
    if user_id:
        try:
            query = query.filter(ActivityLog.user_id == uuid.UUID(user_id))
        except ValueError:
            user_id = ""

    action = request.args.get("action") or ""
    if action:
        query = query.filter(ActivityLog.action == action)

    date_from = request.args.get("date_from") or ""
    if date_from:
        try:
            query = query.filter(ActivityLog.created_at >= datetime.strptime(date_from, "%Y-%m-%d"))
        except ValueError:
            date_from = ""

    date_to = request.args.get("date_to") or ""
    if date_to:
        try:
            query = query.filter(
                ActivityLog.created_at < datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)
            )
        except ValueError:
            date_to = ""

    page = request.args.get("page", 1, type=int)
    pagination = query.order_by(ActivityLog.created_at.desc()).paginate(
        page=page, per_page=PER_PAGE, error_out=False
    )

    users = User.query.order_by(User.username).all()
    actions = [
        row[0]
        for row in ActivityLog.query.with_entities(ActivityLog.action)
        .distinct()
        .order_by(ActivityLog.action)
        .all()
    ]

    return render_template(
        "logs/view.html",
        pagination=pagination,
        logs=pagination.items,
        users=users,
        actions=actions,
        selected_user_id=user_id,
        selected_action=action,
        date_from=date_from,
        date_to=date_to,
    )


@logs_bp.route("/errors")
@permission_required("logs.view")
def view_error_logs():
    """The last week's errors, one entry per problem."""
    problems = recent_problems()
    areas = sorted({problem["area"] for problem in problems})
    area = request.args.get("area") or ""
    only_recent = request.args.get("when") == "hour"
    recent = sum(problem["recent"] for problem in problems)
    shown = [
        problem for problem in problems
        if (not area or problem["area"] == area) and (problem["recent"] or not only_recent)
    ]
    latest = {
        error.id: error
        for error in ErrorLog.query.options(joinedload(ErrorLog.user)).filter(
            ErrorLog.id.in_([problem["latest_id"] for problem in shown[:PROBLEMS_SHOWN]])
        )
    }
    return render_template(
        "logs/problems.html",
        problems=shown[:PROBLEMS_SHOWN],
        left_out=max(0, len(shown) - PROBLEMS_SHOWN),
        latest=latest,
        recent=recent,
        earlier=len(problems) - recent,
        areas=areas,
        selected_area=area,
        only_recent=only_recent,
        traceback_tail=TRACEBACK_TAIL,
        kept_days=get_system_config().error_log_retention_days,
    )


@logs_bp.route("/errors/all")
@permission_required("logs.view")
def view_every_error():
    query = ErrorLog.query.options(joinedload(ErrorLog.user))

    source = request.args.get("source") or ""
    if source:
        query = query.filter(ErrorLog.source == source)

    date_from = request.args.get("date_from") or ""
    if date_from:
        try:
            query = query.filter(ErrorLog.created_at >= datetime.strptime(date_from, "%Y-%m-%d"))
        except ValueError:
            date_from = ""

    date_to = request.args.get("date_to") or ""
    if date_to:
        try:
            query = query.filter(
                ErrorLog.created_at < datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)
            )
        except ValueError:
            date_to = ""

    page = request.args.get("page", 1, type=int)
    pagination = query.order_by(ErrorLog.created_at.desc()).paginate(
        page=page, per_page=PER_PAGE, error_out=False
    )

    sources = [
        row[0]
        for row in ErrorLog.query.with_entities(ErrorLog.source).distinct().order_by(ErrorLog.source).all()
    ]

    return render_template(
        "logs/errors.html",
        pagination=pagination,
        logs=pagination.items,
        sources=sources,
        selected_source=source,
        date_from=date_from,
        date_to=date_to,
    )


@logs_bp.route("/errors/<uuid:error_id>")
@permission_required("logs.view")
def error_detail(error_id):
    """A direct, shareable link to one specific ErrorLog row — used by
    error_detail_link() (app/utils/error_logger.py) wherever a failure is
    surfaced to a user (flash message, inline banner, or JSON error field),
    and by the Share button on the detail dialog itself.

    Deliberately ignores view_error_logs()'s own filtering/pagination: a
    linked error could be old or filtered out by whatever the *viewer's*
    default filters would be, so this always renders exactly the one row
    requested rather than trying to land it on "the right page" of the
    normal list. That also guarantees its error-detail-modal-<id> dialog
    actually exists in the DOM for modal-form.js's data-open-modal
    auto-open to find.
    """
    error = ErrorLog.query.get_or_404(error_id)
    return render_template(
        "logs/errors.html",
        pagination=None,
        logs=[error],
        sources=[],
        selected_source="",
        date_from="",
        date_to="",
        single_error_view=True,
        open_modal=f"error-detail-modal-{error.id}",
    )
