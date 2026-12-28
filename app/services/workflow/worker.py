"""Workflow orchestrator — an independent poll thread from both the build
and deploy workers. It never executes a build, deploy or pod check itself:
each step is just a normal BuildBatch/DeploymentRun/PodCheck, enqueued into the existing
build/deploy queues (see enqueue_build_batch/enqueue_deployment_run) and
executed by their own worker threads exactly as a manual trigger would be.
This loop only watches that BuildBatch/DeploymentRun's status and, once it
reaches a terminal state, decides whether to advance to the WorkflowStep's
next step or stop the run — so a WorkflowRun never competes with a manual
trigger or another workflow for either queue's single-flight slot.
"""
import threading
import time
import uuid
from datetime import datetime

from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models import (
    BuildBatch,
    DeploymentExecution,
    DeploymentRun,
    ImageBuild,
    Object,
    PodCheck,
    Version,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepRun,
)
from app.services.build.prefill import compute_build_prefill
from app.services.build.worker import enqueue_build_batch, fail_queued_builds
from app.services.deployment.pod_check import enqueue_pod_check
from app.services.deployment.worker import enqueue_deployment_run, fail_queued_executions
from app.services.discord.helpers import notify_awaiting_review as discord_notify_awaiting_review
from app.services.discord.helpers import notify_run_finished as discord_notify_run_finished
from app.services.telegram.helpers import notify_awaiting_review, notify_run_finished
from app.services.workflow.resolver import resolve_step_builders, resolve_step_manifests
from app.utils.error_logger import log_error
from app.utils.leader import become_leader
from app.utils.runtime import is_werkzeug_reloader_parent, start_worker_thread

POLL_INTERVAL_SECONDS = 2

BUILD_TERMINAL_STATUSES = {"success", "failed", "partial_failure"}
DEPLOY_TERMINAL_STATUSES = {"success", "failed", "partial_failure"}
CHECK_TERMINAL_STATUSES = {"success", "failed"}
# A run in one of these hasn't finished yet.
ACTIVE_RUN_STATUSES = {"waiting", "queued", "running"}

# Advisory lock: one orchestrator app-wide (app/utils/leader.py). It's what
# lets _check_current_step tell an interrupted start from one still going.
WORKFLOW_LEADER_LOCK_KEY = 917_442_105

_worker_started = False
_worker_lock = threading.Lock()


def awaiting_review_step_runs_for(user):
    """Every awaiting_review WorkflowStepRun the given user can act on — the
    shared review queue behind the dashboard notification, the dedicated
    /workflows/review page, and (mirrored, not routed through this) Telegram's
    /review command: any workflow.run holder who can see the workflow, not
    just whoever triggered the run (same rule as
    workflows.routes._awaiting_review_step_run_or_404).
    """
    if not user or not user.is_authenticated or not user.has_permission("workflow.run"):
        return []
    return [
        step_run
        for step_run in WorkflowStepRun.query.filter_by(status="awaiting_review")
        .options(joinedload(WorkflowStepRun.run).joinedload(WorkflowRun.workflow))
        .order_by(WorkflowStepRun.created_at.desc())
        .all()
        if step_run.run.is_accessible_to(user)
    ]


def enqueue_workflow_run(workflow, triggered_by):
    """Creates one WorkflowRun, queued for the orchestrator to pick up on its
    next tick — mirrors enqueue_build_batch/enqueue_deployment_run's "just
    insert a row and let the worker do the rest" shape.
    """
    run = WorkflowRun(workflow_id=workflow.id, status="queued", triggered_by=triggered_by)
    db.session.add(run)
    db.session.commit()
    return run


def last_tries(step_runs):
    """[(step run, times started)], one per step: its last try. An earlier
    version could start one step hundreds of times in a single run."""
    tries: dict = {}
    for step_run in step_runs:
        tries.setdefault((step_run.workflow_step_id, step_run.step_order), []).append(step_run)
    return [(same[-1], len(same)) for same in tries.values()]


def retry_step(run, step_runs, line):
    """The WorkflowStep a run that failed can be run again from, or None.
    `step_runs` (from last_tries) and `line` (the workflow's steps now) are
    both in run order.
    Everything up to the failed step must still be the same steps in the same
    order, or "the steps before it already worked" isn't true any more.
    """
    if run.status not in ("failed", "completed_with_failures") or run.workflow is None or not run.workflow.is_active:
        return None
    failed = next((i for i, step_run in enumerate(step_runs) if step_run.status == "failed"), None)
    if failed is None:
        return None
    if [s.workflow_step_id for s in step_runs[: failed + 1]] != [step.id for step in line[: failed + 1]]:
        return None
    return line[failed]


def enqueue_run_retry(run_id, triggered_by):
    """Run again from the step that failed, as a new run. Returns
    (run, created): the run already made if someone was first, or
    (None, False) when it can't be carried on (see retry_step).
    """
    # Locked, so two clicks can't both start one.
    run = WorkflowRun.query.filter_by(id=run_id).populate_existing().with_for_update().one()
    existing = WorkflowRun.query.filter_by(retry_of_id=run.id).first()
    if existing is not None:
        db.session.rollback()
        return existing, False
    step_runs = [step_run for step_run, _times in last_tries(run.step_runs.order_by(WorkflowStepRun.created_at).all())]
    step = retry_step(run, step_runs, run.workflow.line_steps.all() if run.workflow else [])
    if step is None:
        db.session.rollback()
        return None, False

    retry = WorkflowRun(
        workflow_id=run.workflow_id,
        status="queued",
        triggered_by=triggered_by,
        retry_of_id=run.id,
        current_step_id=step.id,
    )
    db.session.add(retry)
    db.session.flush()
    now = datetime.utcnow()
    for step_run in step_runs:
        if step_run.workflow_step_id == step.id:
            break
        db.session.add(
            WorkflowStepRun(
                workflow_run_id=retry.id,
                workflow_step_id=step_run.workflow_step_id,
                step_order=step_run.step_order,
                step_type=step_run.step_type,
                status="kept",
                finished_at=now,
            )
        )
    db.session.commit()
    return retry, True


def enqueue_workflow_sequence(workflows, triggered_by, on_failure="stop"):
    """Run in order: one click, several workflows, one after another. The
    first run is queued now; each other one is created "waiting" on the run
    before it, so the whole plan shows in run history straight away and
    _release_waiting_runs starts each when its turn comes.
    """
    sequence_id = uuid.uuid4()
    runs = []
    previous = None
    for position, workflow in enumerate(workflows):
        run = WorkflowRun(
            workflow_id=workflow.id,
            status="queued" if previous is None else "waiting",
            triggered_by=triggered_by,
            sequence_id=sequence_id,
            sequence_position=position,
            after_run=previous,
            sequence_on_failure=on_failure,
        )
        db.session.add(run)
        runs.append(run)
        previous = run
    db.session.commit()
    return runs


def skip_waiting_runs(runs, reason):
    """Marks waiting runs as skipped, so they never start."""
    now = datetime.utcnow()
    for run in runs:
        if run.status == "waiting":
            run.status = "skipped"
            run.skipped_reason = reason
            run.finished_at = now
    db.session.flush()


def _release_waiting_runs():
    """A waiting run starts (becomes queued) once the run before it has
    finished: always after a success, and after anything else only when the
    sequence was set to keep going. Otherwise it's skipped, and the runs
    after it are skipped in turn on the next ticks.
    """
    waiting = WorkflowRun.query.filter_by(status="waiting").with_for_update(skip_locked=True).all()
    for run in waiting:
        before = run.after_run
        if before is not None and before.status in ACTIVE_RUN_STATUSES:
            continue
        if before is not None and before.status != "success" and run.sequence_on_failure != "continue":
            what = "was skipped" if before.status == "skipped" else "didn't succeed"
            skip_waiting_runs([run], f"Skipped because {before.workflow_label} {what}.")
            continue
        workflow = run.workflow
        if workflow is None or not workflow.is_active or workflow.line_steps.count() == 0:
            problem = "is paused" if workflow is not None and not workflow.is_active else "has no steps"
            skip_waiting_runs([run], f"Skipped because this workflow {problem}." if workflow else "Skipped.")
            continue
        run.status = "queued"
    db.session.commit()


def fail_active_runs(runs, reason):
    """Stops queued/running/awaiting-review WorkflowRuns whose workflow or
    current step is being deleted, and skips its waiting ones. A
    build/deploy a step already enqueued keeps running in its own queue;
    only the run stops advancing.
    """
    now = datetime.utcnow()
    skip_waiting_runs(runs, reason)
    for run in runs:
        if run.status not in ("queued", "running"):
            continue
        for step_run in run.step_runs.filter(WorkflowStepRun.status.in_(("running", "awaiting_review"))):
            step_run.status = "failed"
            step_run.error = reason
            step_run.finished_at = now
        run.status = "failed"
        run.has_failed_step = True
        run.finished_at = now
    db.session.flush()


def stop_run(run_id, reason):
    """Ends a run and cancels its builds and deploys still in the queue, those
    of all its step runs. What is already building or deploying finishes: it
    can't be cut off safely. False if the run had already ended."""
    run = WorkflowRun.query.filter_by(id=run_id).populate_existing().with_for_update().one()
    if run.status not in ACTIVE_RUN_STATUSES:
        db.session.rollback()
        return False
    batch_ids = [step_run.batch_id for step_run in run.step_runs if step_run.batch_id]
    deployment_run_ids = [step_run.deployment_run_id for step_run in run.step_runs if step_run.deployment_run_id]
    fail_active_runs([run], reason)
    db.session.commit()  # first, so the orchestrator adds nothing after the cancelling below
    if batch_ids:
        fail_queued_builds(ImageBuild.batch_id.in_(batch_ids), reason)
    if deployment_run_ids:
        fail_queued_executions(DeploymentExecution.run_id.in_(deployment_run_ids), reason)
    db.session.commit()
    return True


def _first_step(workflow_id):
    return WorkflowStep.query.filter_by(workflow_id=workflow_id, on_line=True).order_by(WorkflowStep.order).first()


def _next_step(step):
    return (
        WorkflowStep.query.filter_by(workflow_id=step.workflow_id, on_line=True)
        .filter(WorkflowStep.order > step.order)
        .order_by(WorkflowStep.order)
        .first()
    )


def finish_step(run, step, success):
    """Shared branch point for a step that just reached a terminal outcome —
    whether that's a real BuildBatch/DeploymentRun finishing (see
    _check_current_step) or a step that couldn't even be started (see
    _fail_step). Decides whether the run stops here or moves on.

    Moving on means queued at the next step, which the orchestrator then
    starts: saved in one commit with the caller's own step_run change, so a
    worker that stops here loses nothing, and a web request (reject) never
    starts a step itself.
    """
    if not success:
        run.has_failed_step = True
        if step.on_failure == "stop":
            run.status = "failed"
            run.finished_at = datetime.utcnow()
            db.session.commit()
            notify_run_finished(run)
            discord_notify_run_finished(run)
            return

    next_step = _next_step(step)
    if next_step is None:
        run.status = "completed_with_failures" if run.has_failed_step else "success"
        run.finished_at = datetime.utcnow()
        db.session.commit()
        notify_run_finished(run)
        discord_notify_run_finished(run)
    else:
        run.current_step_id = next_step.id
        run.status = "queued"
        db.session.commit()


def approve_awaiting_step(step_run, bump_type, change_type_id, object_names_text, description, requested_by):
    """Applies a human-reviewed set of build values to an awaiting_review
    WorkflowStepRun and enqueues the real BuildBatch — the shared approval
    logic behind both the web review panel
    (workflows.routes.approve_step_run) and Telegram's approve_review
    callback (app/services/telegram/worker.py). Raises ValueError if the
    step's builders no longer resolve to anything (its group/individual
    selection changed since the run started) — callers turn that into
    whatever user-facing message fits their channel.
    """
    step = step_run.step
    builders = resolve_step_builders(step)
    if not builders:
        raise ValueError("This step's builders no longer resolve to anything.")
    broken = [builder.name for builder in builders if builder.missing_links()]
    if broken:
        raise ValueError(f"These builders need editing first (something they use was deleted): {', '.join(broken)}.")

    version = Version.query.get({builder.version_id for builder in builders}.pop())
    object_names = [name.strip() for name in (object_names_text or "").split(",") if name.strip()]

    batch = enqueue_build_batch(
        version=version,
        bump_type=bump_type,
        builder_branches=[(builder, builder.default_branch) for builder in builders],
        objects=Object.resolve([], object_names) if object_names else [],
        additional_description=(description or "").strip() or None,
        requested_by=requested_by,
        change_type_id=change_type_id,
    )
    step_run.status = "running"
    step_run.batch_id = batch.id
    db.session.commit()
    return batch


def reject_awaiting_step(step_run, reason="Rejected by reviewer."):
    """Fails an awaiting_review WorkflowStepRun without enqueueing anything
    and advances the run via finish_step — shared by the web review
    panel's reject route and Telegram's reject_review callback.
    """
    run = step_run.run
    step = step_run.step
    step_run.status = "failed"
    step_run.error = reason
    step_run.finished_at = datetime.utcnow()
    finish_step(run, step, success=False)


def _fail_step(run, step, message):
    """A step that can't even be started — its group(s)/items resolve to
    nothing, or a build step's resolved builders don't share one Version or
    are missing a default branch. Recorded as a WorkflowStepRun the same as
    any other failed step, just with no BuildBatch/DeploymentRun behind it,
    so run history always shows why.
    """
    step_run = WorkflowStepRun(
        workflow_run_id=run.id,
        workflow_step_id=step.id,
        step_order=step.order,
        step_type=step.step_type,
        status="failed",
        error=message,
        finished_at=datetime.utcnow(),
    )
    db.session.add(step_run)
    finish_step(run, step, success=False)


def _start_step(run, step):
    run.current_step_id = step.id
    run.status = "running"
    if run.started_at is None:
        run.started_at = datetime.utcnow()

    if step.step_type == "build":
        builders = resolve_step_builders(step)
        if not builders:
            db.session.commit()
            _fail_step(run, step, "No builders resolved for this step (its selected group(s)/items are empty).")
            return

        version_ids = {builder.version_id for builder in builders}
        if len(version_ids) > 1:
            db.session.commit()
            _fail_step(run, step, "The resolved builders don't all share the same Version.")
            return

        broken = [f"{builder.name} (needs a new {', '.join(builder.missing_links())})" for builder in builders if builder.missing_links()]
        if broken:
            db.session.commit()
            _fail_step(run, step, f"Can't build: {'; '.join(broken)}.")
            return

        missing_branch = [builder.name for builder in builders if not builder.default_branch]
        if missing_branch:
            db.session.commit()
            _fail_step(run, step, f"No default branch configured for: {', '.join(missing_branch)}.")
            return

        version = Version.query.get(version_ids.pop())
        builder_branches = [(builder, builder.default_branch) for builder in builders]

        if step.auto_generate_build_metadata:
            # Saved first: a failed git sync in there rolls the session back,
            # and the run would be queued again and start this step forever.
            db.session.commit()
            prefill = compute_build_prefill(builder_branches, additional_description=step.additional_description)
            # That can take a while: don't go on if the run was stopped meanwhile.
            db.session.refresh(run, with_for_update=True)
            if run.status != "running":
                db.session.rollback()
                return
            object_names = [obj.name for obj in prefill["matched_objects"]] + prefill["new_object_names"]

            if step.require_review_before_build:
                # Same "never apply raw AI output unseen" rule
                # compute_build_prefill() itself already follows — stash the
                # suggestion and stop here without enqueueing anything; the
                # poll loop's own _check_current_step() already no-ops on any
                # step_run.status != "running", so this run just waits safely
                # until workflows.routes.approve_step_run/reject_step_run
                # acts on it (see WorkflowStepRun's own docstring).
                step_run = WorkflowStepRun(
                    workflow_run_id=run.id,
                    workflow_step_id=step.id,
                    step_order=step.order,
                    step_type=step.step_type,
                    status="awaiting_review",
                    suggested_bump_type=prefill["bump_type"],
                    suggested_change_type_id=prefill["change_type_id"],
                    suggested_object_names=", ".join(object_names) or None,
                    suggested_description=prefill["description"] or None,
                )
                db.session.add(step_run)
                db.session.commit()
                notify_awaiting_review(step_run)
                discord_notify_awaiting_review(step_run)
                return

            bump_type = prefill["bump_type"]
            change_type_id = prefill["change_type_id"]
            objects = Object.resolve([], object_names) if object_names else []
            description = prefill["description"] or step.additional_description
        else:
            bump_type = step.bump_type
            change_type_id = step.change_type_id
            # WorkflowStep.object is still a single free-typed string
            # captured at authoring time (see WorkflowStep's own docstring)
            # — resolved as a "new" name on every run rather than
            # multi-object yet, same get-or-create as any other
            # Object.resolve() call site, so it collapses onto the same real
            # Object row a manual trigger using the same text would.
            objects = Object.resolve([], [step.object])
            description = step.additional_description

        batch = enqueue_build_batch(
            version=version,
            bump_type=bump_type,
            builder_branches=builder_branches,
            objects=objects,
            additional_description=description,
            requested_by=run.triggered_by,
            change_type_id=change_type_id,
        )
        step_run = WorkflowStepRun(
            workflow_run_id=run.id,
            workflow_step_id=step.id,
            step_order=step.order,
            step_type=step.step_type,
            status="running",
            batch_id=batch.id,
        )
    else:
        manifests = resolve_step_manifests(step)
        if not manifests:
            db.session.commit()
            _fail_step(run, step, "No manifests resolved for this step (its selected group(s)/items are empty).")
            return

        step_run = WorkflowStepRun(
            workflow_run_id=run.id,
            workflow_step_id=step.id,
            step_order=step.order,
            step_type=step.step_type,
            status="running",
        )
        if step.step_type == "check":
            check = enqueue_pod_check(manifests, run.triggered_by, wait_seconds=step.check_wait_seconds or 0)
            step_run.pod_check_id = check.id
        else:
            deployment_run, _execution_count = enqueue_deployment_run(
                manifests=manifests, triggered_by=run.triggered_by
            )
            step_run.deployment_run_id = deployment_run.id

    db.session.add(step_run)
    db.session.commit()


def _check_current_step(run):
    step_run = (
        WorkflowStepRun.query.filter_by(workflow_run_id=run.id, workflow_step_id=run.current_step_id)
        .order_by(WorkflowStepRun.created_at.desc())
        .first()
    )
    if step_run is None:
        # Only one orchestrator runs, and it isn't starting this step now, so
        # an earlier start was cut off (worker restarted, or an error). Not
        # started again by itself: its build or deploy may already be queued.
        _fail_step(
            run, run.current_step,
            "Interrupted while this step was starting. Check that its build or deploy isn't already going, then run it again.",
        )
        return
    if step_run.status == "awaiting_review":
        return
    if step_run.status != "running":
        # Left between two steps by a version that saved them separately.
        fail_active_runs([run], "Interrupted between two steps.")
        db.session.commit()
        return

    if step_run.batch_id is not None:
        batch = BuildBatch.query.get(step_run.batch_id)
        underlying_status = batch.status if batch else "failed"
        terminal = underlying_status in BUILD_TERMINAL_STATUSES
    elif step_run.pod_check_id is not None:
        check = db.session.get(PodCheck, step_run.pod_check_id)
        underlying_status = check.status if check else "failed"
        terminal = underlying_status in CHECK_TERMINAL_STATUSES
    else:
        deployment_run = DeploymentRun.query.get(step_run.deployment_run_id)
        underlying_status = deployment_run.status if deployment_run else "failed"
        terminal = underlying_status in DEPLOY_TERMINAL_STATUSES

    if not terminal:
        return

    success = underlying_status == "success"
    step_run.status = "success" if success else "failed"
    step_run.finished_at = datetime.utcnow()

    step = WorkflowStep.query.get(step_run.workflow_step_id)
    finish_step(run, step, success)


def _tick(app):
    """Runs one poll iteration. Both queries below use SELECT ... FOR UPDATE
    SKIP LOCKED (same pattern as app/services/build/worker.py's
    _claim_next_job/app/services/deployment/worker.py's own claim query) —
    gunicorn runs multiple worker *processes* (see entrypoint.sh's
    `--workers 3`), each starting its own workflow-orchestrator thread
    (start_worker's _worker_started guard is a process-local global, so it
    only stops a second thread in the *same* process, not the other
    processes' own threads — identical root cause to the Telegram
    getUpdates 409 bug this app already hit once before). Without row
    locking here, two/three processes' threads could all see the same
    WorkflowRun as "queued" (or "running", mid-step) in the same 2-second
    window and each call _start_step/_check_current_step on it, creating
    duplicate WorkflowStepRuns and duplicate BuildBatches/DeploymentRuns
    for the same step. SKIP LOCKED means a process that loses the race
    simply skips that row this tick rather than blocking or double-acting
    on it — by its next tick the row's status has already moved on.
    Row locks end at the first commit, though, so _poll_loop also makes sure
    only one process runs this at all (WORKFLOW_LEADER_LOCK_KEY).
    """
    with app.app_context():
        _release_waiting_runs()
        # Running ones first, so the step after one that just finished starts in this same tick.
        running_runs = WorkflowRun.query.filter_by(status="running").with_for_update(skip_locked=True).all()
        for run in running_runs:
            if run.status == "running":  # each commit re-reads it: may have been stopped meanwhile
                _check_current_step(run)

        queued_runs = WorkflowRun.query.filter_by(status="queued").with_for_update(skip_locked=True).all()
        for run in queued_runs:
            # Again while a step that couldn't start moved the run on to its next one.
            while run.status == "queued":
                # Set already on a run between steps, or carrying on from a failed one.
                step = run.current_step or _first_step(run.workflow_id)
                if step is None:
                    run.status = "success"
                    run.started_at = datetime.utcnow()
                    run.finished_at = datetime.utcnow()
                    db.session.commit()
                    notify_run_finished(run)
                    discord_notify_run_finished(run)
                else:
                    _start_step(run, step)

        db.session.remove()


def _poll_loop(app):
    become_leader(app, WORKFLOW_LEADER_LOCK_KEY)
    while True:
        try:
            _tick(app)
        except Exception as exc:
            # Same reasoning as app/services/build/worker.py's _poll_loop: an
            # exception raised mid-tick leaves the scoped session's
            # underlying transaction aborted; without rollback+remove here,
            # every subsequent tick's queries keep failing against that same
            # poisoned session, silently and permanently stopping this
            # orchestrator from ever advancing a WorkflowRun again (visible
            # as a run stuck on "queued", never reaching "running") until the
            # process restarts.
            with app.app_context():
                db.session.rollback()
                db.session.remove()
                log_error(
                    source="workflow.worker.poll_loop",
                    exc=exc,
                    description=f"Workflow orchestrator poll loop iteration failed: {exc}",
                )
        time.sleep(POLL_INTERVAL_SECONDS)


def start_worker(app):
    """Start this process's background workflow-orchestrator thread, once.

    Same TESTING-skip and Werkzeug-reloader guards as the build/deploy
    workers' own start_worker — see app/services/build/worker.py for why.
    """
    global _worker_started

    if app.config.get("TESTING"):
        return

    if is_werkzeug_reloader_parent(app):
        return

    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    start_worker_thread(app, _poll_loop, "workflow-orchestrator")
