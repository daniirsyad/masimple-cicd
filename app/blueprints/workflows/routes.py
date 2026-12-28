import uuid

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.orm import joinedload, selectinload

from app.blueprints.workflows import workflows_bp
from app.blueprints.workflows.canvas import CanvasError, canvas_payload, save_canvas
from app.blueprints.workflows.forms import ApproveBuildStepForm, WorkflowForm
from app.blueprints.workflows.runs import STEP_NAMES, describe_runs, retry_versions, snapshot, step_picks
from app.extensions import db
from app.models import (
    ChangeType,
    ImageBuild,
    Role,
    Workflow,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepRun,
)
from app.services.build.prefill import compute_build_prefill
from app.services.build.versioning import BUMP_TYPES
from app.services.workflow.resolver import (
    resolve_builders_from_selection,
)
from app.services.workflow.worker import (
    ACTIVE_RUN_STATUSES,
    approve_awaiting_step,
    awaiting_review_step_runs_for,
    enqueue_run_retry,
    enqueue_workflow_run,
    enqueue_workflow_sequence,
    fail_active_runs,
    reject_awaiting_step,
    skip_waiting_runs,
    stop_run,
)
from app.utils.decorators import permission_required
from app.utils.logger import log_activity

CREATE_PREFIX = "create-workflow-"


def _parse_uuid(value):
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError):
        return None


def _role_choices():
    return [(str(r.id), r.name) for r in Role.query.order_by(Role.name).all()]


def _apply_allowed_roles(workflow, form):
    selected_ids = {uuid.UUID(rid) for rid in form.allowed_role_ids.data}
    workflow.allowed_roles = Role.query.filter(Role.id.in_(selected_ids)).all() if selected_ids else []


def _change_type_choices():
    return [
        (str(ct.id), ct.name)
        for ct in ChangeType.query.filter_by(is_active=True).order_by(ChangeType.name).all()
    ]


def _bump_type_choices():
    return [(bump_type, bump_type.capitalize()) for bump_type in BUMP_TYPES]


def _workflow_or_404(workflow_id):
    workflow = Workflow.query.get_or_404(workflow_id)
    if not workflow.is_accessible_to(current_user):
        abort(403)
    return workflow


def _visible_active_workflows():
    return [
        w
        for w in Workflow.query.filter_by(is_active=True)
        .options(selectinload(Workflow.allowed_roles))
        .order_by(Workflow.name)
        .all()
        if w.is_accessible_to(current_user)
    ]


def _latest_runs_for(workflows):
    """Each workflow's most recent run (any status, waiting included), in one
    query: Postgres DISTINCT ON picks the newest row per workflow."""
    ids = [workflow.id for workflow in workflows]
    if not ids:
        return {}
    runs = (
        WorkflowRun.query.filter(WorkflowRun.workflow_id.in_(ids))
        .options(joinedload(WorkflowRun.after_run).joinedload(WorkflowRun.workflow))
        .order_by(WorkflowRun.workflow_id, WorkflowRun.created_at.desc())
        .distinct(WorkflowRun.workflow_id)
        .all()
    )
    return {run.workflow_id: run for run in runs}


def _step_counts_for(workflows):
    ids = [workflow.id for workflow in workflows]
    if not ids:
        return {}
    rows = (
        db.session.query(WorkflowStep.workflow_id, db.func.count(WorkflowStep.id))
        .filter(WorkflowStep.workflow_id.in_(ids), WorkflowStep.on_line.is_(True))
        .group_by(WorkflowStep.workflow_id)
        .all()
    )
    return dict(rows)


def _group_workflows(workflows):
    """[(group name or None, [workflows])]: named groups A-Z, then Ungrouped."""
    groups: dict = {}
    for workflow in workflows:
        groups.setdefault(workflow.group_name, []).append(workflow)
    named = sorted((name for name in groups if name), key=str.lower)
    return [(name, groups[name]) for name in named] + ([(None, groups[None])] if None in groups else [])


def _group_name_suggestions():
    return [
        row[0]
        for row in Workflow.query.with_entities(Workflow.group_name)
        .filter(Workflow.group_name.isnot(None))
        .distinct()
        .order_by(Workflow.group_name)
    ]


def _active_sequences():
    """Run-in-order sequences still going that this user can see, each as
    its runs in order, for the banner on the Workflows page."""
    sequence_ids = [
        row[0]
        for row in db.session.query(WorkflowRun.sequence_id)
        .filter(WorkflowRun.sequence_id.isnot(None), WorkflowRun.status.in_(("waiting", "queued", "running")))
        .distinct()
    ]
    if not sequence_ids:
        return []
    runs = (
        WorkflowRun.query.filter(WorkflowRun.sequence_id.in_(sequence_ids))
        .options(joinedload(WorkflowRun.workflow).selectinload(Workflow.allowed_roles))
        .order_by(WorkflowRun.created_at, WorkflowRun.sequence_position)
        .all()
    )
    sequences: dict = {}
    for run in runs:
        sequences.setdefault(run.sequence_id, []).append(run)
    return [
        {
            "id": sequence_id,
            "runs": sequence_runs,
            "current": next((r for r in sequence_runs if r.status in ("queued", "running")), None),
            "waiting": sum(1 for r in sequence_runs if r.status == "waiting"),
        }
        for sequence_id, sequence_runs in sequences.items()
        if all(r.is_accessible_to(current_user) for r in sequence_runs)
    ]


def _render_index(create_form=None, open_modal=None):
    if create_form is None:
        create_form = WorkflowForm(prefix=CREATE_PREFIX)
    create_form.allowed_role_ids.choices = _role_choices()

    workflows = _visible_active_workflows()

    return render_template(
        "workflows/index.html",
        workflows=workflows,
        groups=_group_workflows(workflows),
        step_counts=_step_counts_for(workflows),
        create_form=create_form,
        open_modal=open_modal,
        latest_runs=_latest_runs_for(workflows),
        active_sequences=_active_sequences(),
        group_name_suggestions=_group_name_suggestions(),
    )


def _render_archived():
    workflows = [
        w for w in Workflow.query.filter_by(is_active=False).order_by(Workflow.name).all()
        if w.is_accessible_to(current_user)
    ]
    return render_template("workflows/archived.html", workflows=workflows)


@workflows_bp.route("/")
@permission_required("workflow.view")
def index():
    return _render_index()


@workflows_bp.route("/statuses")
@permission_required("workflow.view")
def statuses():
    """Polled by the index page (see workflows.js) to auto-refresh the Last
    Run column without a manual reload — deliberately just {workflow_id:
    latest run status/id}, not a full HTML re-render, so an unrelated field
    a poll can't see changing (e.g. an edit made from another tab) never
    forces the page to reload; a change here always means an actual run
    advanced.
    """
    workflows = _visible_active_workflows()
    latest_runs = _latest_runs_for(workflows)
    return jsonify(
        {
            str(workflow.id): {"id": str(run.id), "status": run.status} if (run := latest_runs.get(workflow.id)) else None
            for workflow in workflows
        }
    )


@workflows_bp.route("/archived")
@permission_required("workflow.view")
def archived():
    return _render_archived()


@workflows_bp.route("/create", methods=["POST"])
@permission_required("workflow.manage")
def create_workflow():
    form = WorkflowForm(prefix=CREATE_PREFIX)
    form.allowed_role_ids.choices = _role_choices()

    if form.validate_on_submit():
        workflow = Workflow(
            name=form.name.data,
            description=(form.description.data or "").strip() or None,
            group_name=(form.group_name.data or "").strip() or None,
            is_active=form.is_active.data,
            created_by=current_user.id,
        )
        _apply_allowed_roles(workflow, form)
        db.session.add(workflow)
        db.session.commit()

        log_activity(
            action="CREATE_WORKFLOW",
            target_type="workflow",
            target_id=str(workflow.id),
            description=f"Created workflow '{workflow.name}'",
        )

        flash(f"Workflow '{workflow.name}' created.", "success")
        return redirect(url_for("workflows.view_workflow", workflow_id=workflow.id))

    return _render_index(create_form=form, open_modal="create-workflow-modal")


RECENT_RUNS = 20


def _recent_runs(workflow):
    runs = (
        workflow.runs.options(joinedload(WorkflowRun.triggerer))
        .order_by(WorkflowRun.created_at.desc())
        .limit(RECENT_RUNS)
        .all()
    )
    return {
        "runs": describe_runs(runs, workflow.line_steps.all()) if runs else [],
        "runs_active": any(run.status in ACTIVE_RUN_STATUSES for run in runs),
    }


def _render_view(workflow, edit_form=None, open_modal=None):
    if edit_form is None:
        edit_form = WorkflowForm(obj=workflow)
        edit_form.allowed_role_ids.data = [str(role.id) for role in workflow.allowed_roles]
    edit_form.allowed_role_ids.choices = _role_choices()

    run_count = workflow.runs.count()
    delete_workflow_impact = (
        f"{run_count} past run(s) keep its name; a run in progress stops." if run_count else None
    )
    canvas = canvas_payload(workflow)

    return render_template(
        "workflows/view.html",
        workflow=workflow,
        canvas=canvas,
        **_recent_runs(workflow),
        delete_workflow_impact=delete_workflow_impact,
        edit_form=edit_form,
        open_modal=open_modal,
        group_name_suggestions=_group_name_suggestions(),
    )


@workflows_bp.route("/<uuid:workflow_id>")
@permission_required("workflow.view")
def view_workflow(workflow_id):
    workflow = _workflow_or_404(workflow_id)
    return _render_view(workflow)


@workflows_bp.route("/<uuid:workflow_id>/runs")
@permission_required("workflow.view")
def recent_runs(workflow_id):
    """Just the Recent runs list, re-fetched by itself while a run is going
    (refreshing the whole page would drop unsaved step changes)."""
    workflow = _workflow_or_404(workflow_id)
    return render_template("workflows/_runs.html", workflow=workflow, **_recent_runs(workflow))


@workflows_bp.route("/<uuid:workflow_id>/edit", methods=["POST"])
@permission_required("workflow.manage")
def edit_workflow(workflow_id):
    workflow = Workflow.query.get_or_404(workflow_id)
    form = WorkflowForm()
    form.allowed_role_ids.choices = _role_choices()

    if form.validate_on_submit():
        workflow.name = form.name.data
        workflow.description = (form.description.data or "").strip() or None
        workflow.group_name = (form.group_name.data or "").strip() or None
        workflow.is_active = form.is_active.data
        _apply_allowed_roles(workflow, form)
        db.session.commit()

        log_activity(
            action="UPDATE_WORKFLOW",
            target_type="workflow",
            target_id=str(workflow.id),
            description=f"Updated workflow '{workflow.name}'",
        )

        flash(f"Workflow '{workflow.name}' updated.", "success")
        return redirect(url_for("workflows.view_workflow", workflow_id=workflow.id))

    return _render_view(workflow, edit_form=form, open_modal="edit-workflow-modal")


@workflows_bp.route("/<uuid:workflow_id>/delete", methods=["POST"])
@permission_required("workflow.manage")
def delete_workflow(workflow_id):
    workflow = Workflow.query.get_or_404(workflow_id)

    name = workflow.name
    workflow_id_str = str(workflow.id)
    runs = WorkflowRun.query.filter_by(workflow_id=workflow.id)
    fail_active_runs(runs.all(), f"Workflow '{name}' was deleted.")
    # Run history stays, keeping the name; its step runs keep order/type.
    step_ids = [step.id for step in workflow.steps]
    if step_ids:
        WorkflowStepRun.query.filter(WorkflowStepRun.workflow_step_id.in_(step_ids)).update(
            {"workflow_step_id": None}, synchronize_session=False
        )
    runs.update({"workflow_id": None, "workflow_name": name, "current_step_id": None}, synchronize_session=False)
    # Cascades to this workflow's WorkflowSteps (and their group/item
    # selections) — see the cascade="all, delete-orphan" on
    # Workflow.steps/WorkflowStep.selected_groups.
    db.session.delete(workflow)
    db.session.commit()

    log_activity(
        action="DELETE_WORKFLOW",
        target_type="workflow",
        target_id=workflow_id_str,
        description=f"Deleted workflow '{name}'",
    )

    flash(f"Workflow '{name}' deleted.", "success")
    return redirect(url_for("workflows.index"))


@workflows_bp.route("/<uuid:workflow_id>/archive", methods=["POST"])
@permission_required("workflow.manage")
def archive_workflow(workflow_id):
    # Reuses the same is_active column the Edit form's own "Active" checkbox
    # already writes — this is just a guided shortcut for the "can't delete,
    # do this instead" case, not a separate concept.
    workflow = Workflow.query.get_or_404(workflow_id)
    workflow.is_active = False
    db.session.commit()

    log_activity(
        action="ARCHIVE_WORKFLOW",
        target_type="workflow",
        target_id=str(workflow.id),
        description=f"Archived workflow '{workflow.name}'",
    )

    flash(f"'{workflow.name}' archived.", "info")
    return redirect(url_for("workflows.index"))


@workflows_bp.route("/<uuid:workflow_id>/restore", methods=["POST"])
@permission_required("workflow.manage")
def restore_workflow(workflow_id):
    workflow = Workflow.query.get_or_404(workflow_id)
    workflow.is_active = True
    db.session.commit()

    log_activity(
        action="RESTORE_WORKFLOW",
        target_type="workflow",
        target_id=str(workflow.id),
        description=f"Restored workflow '{workflow.name}'",
    )

    flash(f"'{workflow.name}' restored.", "success")
    return redirect(url_for("workflows.archived"))


@workflows_bp.route("/<uuid:workflow_id>/steps/build/preview", methods=["POST"])
@permission_required("workflow.manage")
def build_step_preview(workflow_id):
    """The canvas's "Fill in from commits" on a build card set by hand: the
    same version bump guess and AI draft (compute_build_prefill) as the Image
    Builder's "Preview from Git", for the card's current selection. It only
    fills the card's fields; every later run replays what gets saved.
    """
    _workflow_or_404(workflow_id)

    group_names = request.form.getlist("group_names")
    builder_ids = [bid for bid in (_parse_uuid(raw) for raw in request.form.getlist("builder_ids")) if bid is not None]

    builders = resolve_builders_from_selection(group_names, builder_ids)
    if not builders:
        return jsonify({"error": "Select at least one Builder group or individual Builder first."}), 400

    if len({builder.version_id for builder in builders}) > 1:
        return jsonify({"error": "The selected Builders don't all share the same Version."}), 400

    if ImageBuild.query.filter_by(status="running").first() is not None:
        return jsonify({"error": "A build is currently running — try again once it finishes."}), 409

    additional_description = (request.form.get("additional_description") or "").strip()
    prefill = compute_build_prefill(
        [(builder, builder.default_branch) for builder in builders],
        additional_description=additional_description,
    )

    object_names = [obj.name for obj in prefill["matched_objects"]] + prefill["new_object_names"]

    return jsonify(
        {
            "bump_type": prefill["bump_type"],
            "object": ", ".join(object_names),
            "change_type_id": str(prefill["change_type_id"]) if prefill["change_type_id"] else None,
            "description": prefill["description"],
            "commit_count": prefill["commit_count"],
        }
    )


@workflows_bp.route("/<uuid:workflow_id>/steps", methods=["POST"])
@permission_required("workflow.manage")
def save_steps(workflow_id):
    """Saves the whole canvas at once (js/workflow-canvas.js), so a run never
    sees a half-rewired line."""
    workflow = Workflow.query.get_or_404(workflow_id)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid payload."}), 400
    try:
        workflow = save_canvas(workflow.id, payload)
    except CanvasError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc), "step": exc.step}), exc.status

    log_activity(
        action="EDIT_WORKFLOW_STEPS",
        target_type="workflow",
        target_id=str(workflow.id),
        description=f"Changed the steps of workflow '{workflow.name}' ({workflow.line_steps.count()} on the line)",
    )
    return jsonify(canvas_payload(workflow))


@workflows_bp.route("/<uuid:workflow_id>/run", methods=["POST"])
@permission_required("workflow.run")
def run_workflow(workflow_id):
    workflow = _workflow_or_404(workflow_id)

    if not workflow.is_active:
        flash(f"'{workflow.name}' is inactive — activate it before running.", "error")
        return redirect(url_for("workflows.view_workflow", workflow_id=workflow.id))

    if workflow.line_steps.count() == 0:
        flash("Add at least one step before running this workflow.", "error")
        return redirect(url_for("workflows.view_workflow", workflow_id=workflow.id))

    run = enqueue_workflow_run(workflow, triggered_by=current_user.id)

    log_activity(
        action="TRIGGER_WORKFLOW_RUN",
        target_type="workflow_run",
        target_id=str(run.id),
        description=f"Triggered a run of workflow '{workflow.name}'",
    )

    flash(f"Workflow '{workflow.name}' queued to run.", "success")
    return redirect(url_for("workflows.view_run", run_id=run.id))


MAX_RUN_IN_ORDER = 20


@workflows_bp.route("/run-in-order", methods=["POST"])
@permission_required("workflow.run")
def run_in_order():
    """Run several workflows one after another from one click (the tick
    boxes on the Workflows page). workflow_ids come in run order."""
    ids = [_parse_uuid(value) for value in request.form.getlist("workflow_ids")]
    on_failure = request.form.get("on_failure", "stop")
    if not ids or None in ids or len(set(ids)) != len(ids) or len(ids) > MAX_RUN_IN_ORDER:
        flash(f"Pick between 1 and {MAX_RUN_IN_ORDER} different workflows to run.", "error")
        return redirect(url_for("workflows.index"))
    if on_failure not in ("stop", "continue"):
        on_failure = "stop"

    found = {w.id: w for w in Workflow.query.filter(Workflow.id.in_(ids)).all()}
    step_counts = _step_counts_for(found.values())
    workflows = []
    for workflow_id in ids:
        workflow = found.get(workflow_id)
        if workflow is None or not workflow.is_accessible_to(current_user):
            flash("One of the picked workflows no longer exists or isn't yours to run.", "error")
            return redirect(url_for("workflows.index"))
        if not workflow.is_active or not step_counts.get(workflow.id):
            problem = "is paused" if not workflow.is_active else "has no steps"
            flash(f"'{workflow.name}' {problem}, so it can't run. Nothing was started.", "error")
            return redirect(url_for("workflows.index"))
        workflows.append(workflow)

    runs = enqueue_workflow_sequence(workflows, triggered_by=current_user.id, on_failure=on_failure)
    names = ", ".join(w.name for w in workflows)
    log_activity(
        action="TRIGGER_WORKFLOW_SEQUENCE",
        target_type="workflow_run",
        target_id=str(runs[0].id),
        description=f"Ran {len(workflows)} workflow(s) in order ({'stop' if on_failure == 'stop' else 'keep going'} "
        f"if one fails): {names}",
    )
    flash(
        f"'{workflows[0].name}' queued to run."
        if len(workflows) == 1
        else f"Running {len(workflows)} workflows in order, starting with '{workflows[0].name}'.",
        "success",
    )
    return redirect(url_for("workflows.index"))


@workflows_bp.route("/sequences/<uuid:sequence_id>/cancel", methods=["POST"])
@permission_required("workflow.run")
def cancel_sequence(sequence_id):
    """Skips the runs of a run-in-order sequence that haven't started yet;
    the one already running finishes on its own."""
    runs = WorkflowRun.query.filter_by(sequence_id=sequence_id).all()
    if not runs:
        abort(404)
    if not all(run.is_accessible_to(current_user) for run in runs):
        abort(403)
    waiting = [run for run in runs if run.status == "waiting"]
    skip_waiting_runs(waiting, f"Cancelled by {current_user.username}.")
    db.session.commit()
    log_activity(
        action="CANCEL_WORKFLOW_SEQUENCE",
        target_type="workflow_run",
        target_id=str(runs[0].id),
        description=f"Cancelled {len(waiting)} waiting workflow run(s) of a run-in-order sequence",
    )
    flash(
        f"Cancelled {len(waiting)} waiting workflow{'' if len(waiting) == 1 else 's'}." if waiting else "Nothing was waiting.",
        "info",
    )
    return redirect(url_for("workflows.index"))


def _approve_step_run_prefix(step_run_id):
    return f"approve-{step_run_id}-"


def _review_form_for(step_run):
    form = ApproveBuildStepForm(prefix=_approve_step_run_prefix(step_run.id))
    form.bump_type.choices = _bump_type_choices()
    form.change_type_id.choices = _change_type_choices()
    if not form.is_submitted():
        form.bump_type.data = step_run.suggested_bump_type
        form.change_type_id.data = (
            str(step_run.suggested_change_type_id) if step_run.suggested_change_type_id else None
        )
        form.object.data = step_run.suggested_object_names
        form.description.data = step_run.suggested_description
    return form


@workflows_bp.route("/review")
@permission_required("workflow.run")
def review_queue():
    """Every build step awaiting review this user can act on, in one place —
    same shared queue as the dashboard's notification banner and Telegram's
    /review, but with the real approve/reject forms inline instead of just
    linking out to each run one at a time.
    """
    step_runs = awaiting_review_step_runs_for(current_user)
    review_forms = {step_run.id: _review_form_for(step_run) for step_run in step_runs}

    return render_template("workflows/review.html", step_runs=step_runs, review_forms=review_forms)


def _run_or_404(run_id):
    run = WorkflowRun.query.get_or_404(run_id)
    if not run.is_accessible_to(current_user):
        abort(403)
    return run


def _describe_run(run):
    line = run.workflow.line_steps.all() if run.workflow else []
    return describe_runs([run], line, details=True)[0], line


@workflows_bp.route("/runs/<uuid:run_id>")
@permission_required("workflow.view")
def view_run(run_id):
    run = _run_or_404(run_id)
    described, line = _describe_run(run)
    review_forms = {
        str(step_run.id): _review_form_for(step_run) for step_run in run.step_runs.filter_by(status="awaiting_review")
    }
    sequence_runs = (
        WorkflowRun.query.filter_by(sequence_id=run.sequence_id).order_by(WorkflowRun.sequence_position).all()
        if run.sequence_id
        else []
    )

    return render_template(
        "workflows/run.html",
        run=run,
        described=described,
        step_names=STEP_NAMES,
        snapshot=snapshot(described),
        is_active=run.status in ACTIVE_RUN_STATUSES,
        can_run_all=bool(run.workflow and run.workflow.is_active and line) and run.status not in ACTIVE_RUN_STATUSES,
        picks=step_picks(line),
        retry_versions=retry_versions(line, described["failed"]["step_id"]) if described["can_retry"] else [],
        review_forms=review_forms,
        sequence_runs=sequence_runs,
    )


@workflows_bp.route("/runs/<uuid:run_id>/status")
@permission_required("workflow.view")
def run_status(run_id):
    """Polled by the run page (js/workflow-run.js)."""
    run = _run_or_404(run_id)
    described, _line = _describe_run(run)
    return jsonify({"status": run.status, "steps": described["steps"], "snapshot": snapshot(described)})


@workflows_bp.route("/runs/<uuid:run_id>/retry", methods=["POST"])
@permission_required("workflow.run")
def retry_run(run_id):
    """Run again from the step that failed. The failed run stays as it is."""
    run = _run_or_404(run_id)
    retry, created = enqueue_run_retry(run.id, triggered_by=current_user.id)
    if retry is None:
        flash("This run can't carry on from where it stopped: its workflow changed since. Run all its steps instead.", "error")
        return redirect(url_for("workflows.view_run", run_id=run_id))
    if not created:
        flash("This run was already run again. Here is that run.", "info")
        return redirect(url_for("workflows.view_run", run_id=retry.id))

    number = retry.step_runs.count() + 1
    log_activity(
        action="RETRY_WORKFLOW_RUN",
        target_type="workflow_run",
        target_id=str(retry.id),
        description=f"Ran workflow '{retry.workflow_label}' again from step {number}, after run {run_id} failed there",
    )
    flash(f"Running again from step {number}.", "success")
    return redirect(url_for("workflows.view_run", run_id=retry.id))


@workflows_bp.route("/runs/<uuid:run_id>/stop", methods=["POST"])
@permission_required("workflow.run")
def stop_workflow_run(run_id):
    run = _run_or_404(run_id)
    if not stop_run(run.id, f"Stopped by {current_user.username}."):
        flash("This run had already ended.", "info")
        return redirect(url_for("workflows.view_run", run_id=run_id))
    log_activity(
        action="STOP_WORKFLOW_RUN",
        target_type="workflow_run",
        target_id=str(run_id),
        description=f"Stopped a run of workflow '{run.workflow_label}'",
    )
    flash("Run stopped. Its waiting builds and deploys were cancelled; one already going will still finish.", "success")
    return redirect(url_for("workflows.view_run", run_id=run_id))


def _awaiting_review_step_run_or_404(step_run_id):
    step_run = WorkflowStepRun.query.get_or_404(step_run_id)
    if not step_run.run.is_accessible_to(current_user):
        abort(403)
    if step_run.status != "awaiting_review":
        abort(404)
    return step_run


@workflows_bp.route("/step-runs/<uuid:step_run_id>/approve", methods=["POST"])
@permission_required("workflow.run")
def approve_step_run(step_run_id):
    step_run = _awaiting_review_step_run_or_404(step_run_id)
    run = step_run.run

    form = ApproveBuildStepForm(prefix=_approve_step_run_prefix(step_run.id))
    form.bump_type.choices = _bump_type_choices()
    form.change_type_id.choices = _change_type_choices()

    if not form.validate_on_submit():
        flash("Fill in Version Bump and Change Type before approving.", "error")
        return redirect(url_for("workflows.view_run", run_id=run.id))

    try:
        approve_awaiting_step(
            step_run,
            bump_type=form.bump_type.data,
            change_type_id=uuid.UUID(form.change_type_id.data),
            object_names_text=form.object.data,
            description=form.description.data,
            requested_by=current_user.id,
        )
    except ValueError as exc:
        flash(f"Could not approve — {exc}", "error")
        return redirect(url_for("workflows.view_run", run_id=run.id))

    log_activity(
        action="APPROVE_WORKFLOW_BUILD_STEP",
        target_type="workflow_run",
        target_id=str(run.id),
        description=f"Approved AI-suggested build metadata for a step in workflow '{run.workflow_label}'",
    )

    flash("Build approved — queued.", "success")
    return redirect(url_for("workflows.view_run", run_id=run.id))


@workflows_bp.route("/step-runs/<uuid:step_run_id>/reject", methods=["POST"])
@permission_required("workflow.run")
def reject_step_run(step_run_id):
    step_run = _awaiting_review_step_run_or_404(step_run_id)
    run = step_run.run

    reject_awaiting_step(step_run)

    log_activity(
        action="REJECT_WORKFLOW_BUILD_STEP",
        target_type="workflow_run",
        target_id=str(run.id),
        description=f"Rejected AI-suggested build metadata for a step in workflow '{run.workflow_label}'",
    )

    flash("Build step rejected.", "info")
    return redirect(url_for("workflows.view_run", run_id=run.id))
