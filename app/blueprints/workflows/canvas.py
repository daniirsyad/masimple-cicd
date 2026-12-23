"""The workflow canvas: the whole step layout as one JSON document, read by
js/workflow-canvas.js and saved back in one request. The run order is still
WorkflowStep.order; wires only show and change it."""
import hashlib
import json
import uuid

from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models import (
    Builder,
    ChangeType,
    DeploymentManifest,
    Workflow,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepGroup,
    WorkflowStepRun,
)
from app.models.workflow_step import ON_FAILURE_OPTIONS, STEP_TYPES
from app.services.build.versioning import BUMP_TYPES
from app.services.deployment.pod_check import WAIT_CHOICES
from app.services.workflow.worker import ACTIVE_RUN_STATUSES, fail_active_runs

MAX_POSITION = 20000


class CanvasError(ValueError):
    """A save that can't be applied. `step` is the client's key of the card at fault."""

    def __init__(self, message, step=None, status=400):
        super().__init__(message)
        self.step = step
        self.status = status


def _steps(workflow):
    return workflow.steps.options(
        selectinload(WorkflowStep.selected_builders), selectinload(WorkflowStep.selected_manifests)
    ).all()


def _picked(step):
    return step.selected_builders if step.step_type == "build" else step.selected_manifests


def _state(workflow, steps):
    groups: dict = {}
    if steps:
        for row in WorkflowStepGroup.query.filter(WorkflowStepGroup.workflow_step_id.in_([s.id for s in steps])):
            groups.setdefault(row.workflow_step_id, []).append(row.group_name)
    ids = {str(step.id) for step in steps}
    loose = {str(step.id) for step in steps if not step.on_line}
    layout = workflow.canvas_layout or {}
    positions = layout.get("positions") or {}
    return {
        "steps": {
            str(step.id): {
                "type": step.step_type,
                "groups": sorted(groups.get(step.id, [])),
                "items": sorted(str(item.id) for item in _picked(step)),
                "auto": step.auto_generate_build_metadata,
                "review": step.require_review_before_build,
                "bump": step.bump_type or "",
                "change": str(step.change_type_id or ""),
                "object": step.object or "",
                "notes": step.additional_description or "",
                "wait": step.check_wait_seconds or 0,
                "fail": step.on_failure,
            }
            for step in steps
        },
        "line": [str(step.id) for step in steps if step.on_line],
        "wires": {a: b for a, b in (layout.get("wires") or {}).items() if a in loose and b in loose},
        # All or nothing: with any card unplaced, the page lays them all out itself.
        "positions": positions if ids and set(positions) == ids else {},
    }


def _revision(state):
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def _sources(rows, picked):
    """What a step can pick: active groups, and active ungrouped rows. A
    grouped row is only reachable through its group. `names`/`gone` also
    cover rows a step picked earlier that are no longer offered."""
    groups: dict = {}
    for row in rows:
        if row.group_name:
            groups.setdefault(row.group_name, []).append(row.name)
    return {
        "groups": groups,
        "items": [str(row.id) for row in rows if not row.group_name],
        "names": {str(row.id): row.name for row in [*rows, *picked]},
        "gone": [str(row.id) for row in picked if not row.is_active],
    }


def canvas_payload(workflow):
    """Everything the page needs to draw and edit the steps."""
    steps = _steps(workflow)
    state = _state(workflow, steps)
    builders = Builder.query.filter_by(is_active=True).order_by(Builder.name).all()
    manifests = (
        DeploymentManifest.query.filter_by(is_active=True)
        .order_by(DeploymentManifest.order, DeploymentManifest.name)
        .all()
    )
    change_types = ChangeType.query.filter_by(is_active=True).order_by(ChangeType.name).all()
    used = [step.change_type for step in steps if step.change_type and step.change_type not in change_types]
    running = WorkflowRun.query.filter(
        WorkflowRun.workflow_id == workflow.id, WorkflowRun.status.in_(ACTIVE_RUN_STATUSES)
    )
    return {
        "state": state,
        "revision": _revision(state),
        "running": [str(run.current_step_id) for run in running if run.current_step_id],
        "builders": _sources(builders, [b for step in steps for b in step.selected_builders]),
        "manifests": _sources(manifests, [m for step in steps for m in step.selected_manifests]),
        "bumps": list(BUMP_TYPES),
        "changes": [[str(ct.id), ct.name] for ct in [*change_types, *dict.fromkeys(used)]],
        "waits": [list(choice) for choice in WAIT_CHOICES],
    }


def _is_strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _check_wires(steps, line, wires):
    if not _is_strings(line) or len(set(line)) != len(line) or not set(line) <= set(steps):
        raise CanvasError("The line of steps isn't valid. Reload the page and try again.")
    loose = set(steps) - set(line)
    if (
        not isinstance(wires, dict)
        or not _is_strings(list(wires.values()))
        or not (set(wires) | set(wires.values())) <= loose
        or len(set(wires.values())) != len(wires)
    ):
        raise CanvasError("The wires aren't valid. Reload the page and try again.")
    for start in wires:
        at = wires.get(start)
        while at and at != start:
            at = wires.get(at)
        if at == start:
            raise CanvasError("Those wires make a loop. A run goes through each step once.", start)


def _clean_positions(steps, positions):
    if not positions:
        return {}
    try:
        if not isinstance(positions, dict) or set(positions) != set(steps):
            raise ValueError
        return {key: [min(MAX_POSITION, max(0, int(n))) for n in (x, y)] for key, (x, y) in positions.items()}
    except (TypeError, ValueError, OverflowError):
        raise CanvasError("The card positions aren't valid. Reload the page and try again.") from None


def _apply(step, key, data, on_line, options):
    """Checks one card's values and puts them on its step. A card off the
    line may be unfinished; one on the line must be able to run."""
    build = step.step_type == "build"
    source = options["builders" if build else "manifests"]
    old = options["state"]["steps"].get(key, {})
    groups, items = data.get("groups"), data.get("items")
    if not _is_strings(groups) or not _is_strings(items):
        raise CanvasError("This step's selection isn't valid.", key)
    if not set(groups) <= set(source["groups"]) | set(old.get("groups", [])):
        raise CanvasError("A group picked here no longer exists. Remove it and pick another.", key)
    if not set(items) <= set(source["items"]) | set(old.get("items", [])):
        raise CanvasError("Something picked here is no longer available on its own. Remove it and pick again.", key)
    if on_line and not groups and not items:
        raise CanvasError("This step has nothing picked. Choose what it works on, or take it off the line.", key)
    if data.get("fail") not in ON_FAILURE_OPTIONS:
        raise CanvasError("Choose what happens if this step fails.", key)

    step.on_failure = data["fail"]
    step.on_line = on_line
    if build:
        auto = data.get("auto") is True
        bump, change = data.get("bump") or None, data.get("change") or None
        name, notes = str(data.get("object") or "").strip(), str(data.get("notes") or "").strip()
        if not auto:
            if bump not in (None, *BUMP_TYPES) or change not in (None, *(value for value, _ in options["changes"])):
                raise CanvasError("Pick the version bump and change type again.", key)
            if len(name) > 255:
                raise CanvasError("The object can be at most 255 characters.", key)
            if on_line and not (bump and change and name):
                raise CanvasError("Fill in the version bump, change type and object, or use From commits.", key)
        step.auto_generate_build_metadata = auto
        step.require_review_before_build = data.get("review") is not False
        step.bump_type = None if auto else bump
        step.change_type_id = uuid.UUID(change) if change and not auto else None
        step.object = None if auto else name or None
        step.additional_description = notes or None
    elif step.step_type == "check":
        if data.get("wait") not in [*(value for value, _ in WAIT_CHOICES), old.get("wait", 0)]:
            raise CanvasError("Choose how long to wait for pods.", key)
        step.check_wait_seconds = data["wait"]

    model = Builder if build else DeploymentManifest
    rows = model.query.filter(model.id.in_([uuid.UUID(item) for item in items])).all() if items else []
    if build:
        step.selected_builders = rows
    else:
        step.selected_manifests = rows
    if set(groups) != set(old.get("groups", [])):
        WorkflowStepGroup.query.filter_by(workflow_step_id=step.id).delete(synchronize_session=False)
        db.session.add_all(WorkflowStepGroup(workflow_step_id=step.id, group_name=g) for g in sorted(set(groups)))


def _stop_runs_on(step_ids, reason):
    if step_ids:
        fail_active_runs(WorkflowRun.query.filter(WorkflowRun.current_step_id.in_(step_ids)).all(), reason)


def _delete_steps(steps):
    """Runs on a deleted step stop; its past step runs stay in run history."""
    ids = [step.id for step in steps]
    if not ids:
        return
    _stop_runs_on(ids, "The step it was on was deleted.")
    WorkflowRun.query.filter(WorkflowRun.current_step_id.in_(ids)).update(
        {"current_step_id": None}, synchronize_session=False
    )
    WorkflowStepRun.query.filter(WorkflowStepRun.workflow_step_id.in_(ids)).update(
        {"workflow_step_id": None}, synchronize_session=False
    )
    for step in steps:
        db.session.delete(step)


def save_canvas(workflow_id, payload):
    """Replaces the workflow's steps with the canvas's. All or nothing: the
    caller rolls back on CanvasError."""
    # Locked, so two saves can't both pass the revision check below.
    workflow = Workflow.query.filter_by(id=workflow_id).with_for_update().one()
    options = canvas_payload(workflow)
    if payload.get("revision") != options["revision"]:
        raise CanvasError(
            "This workflow's steps changed since you opened it. Reload to see them; your unsaved changes will be lost.",
            status=409,
        )
    cards, line, wires = payload.get("steps"), payload.get("line"), payload.get("wires")
    if not isinstance(cards, dict) or not all(isinstance(card, dict) for card in cards.values()):
        raise CanvasError("The steps aren't valid. Reload the page and try again.")
    _check_wires(cards, line, wires)
    positions = _clean_positions(cards, payload.get("positions"))

    existing = {str(step.id): step for step in _steps(workflow)}
    _delete_steps([step for key, step in existing.items() if key not in cards])
    _stop_runs_on(
        [step.id for key, step in existing.items() if key in cards and step.on_line and key not in line],
        "The step it was on was taken off the line.",
    )

    ids = {}
    for order, key in enumerate([*line, *(key for key in cards if key not in line)]):
        step, kind = existing.get(key), cards[key].get("type")
        if kind not in STEP_TYPES or (step and step.step_type != kind):
            raise CanvasError("This step's type isn't valid.", key)
        if step is None:
            step = WorkflowStep(id=uuid.uuid4(), workflow_id=workflow.id, step_type=kind, on_failure="stop")
            db.session.add(step)
        step.order = order
        ids[key] = str(step.id)
        _apply(step, key, cards[key], key in line, options)

    workflow.canvas_layout = {
        "positions": {ids[key]: at for key, at in positions.items()},
        "wires": {ids[a]: ids[b] for a, b in wires.items()},
    }
    db.session.commit()
    return workflow
