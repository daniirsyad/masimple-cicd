"""Workflow runs in the words and shapes the pages draw: each run's steps as
one list, for the run page's cards and the small line in Recent runs."""
import hashlib
import json

from flask import url_for
from sqlalchemy.orm import joinedload

from app.models import (
    DeploymentExecution,
    ImageBuild,
    PodCheckResult,
    WorkflowRun,
    WorkflowStepGroup,
    WorkflowStepRun,
)
from app.services.deployment.resolver import UnresolvedPlaceholderError, resolve_manifest, split_image_ref
from app.services.workflow.resolver import resolve_step_manifests
from app.services.workflow.worker import ACTIVE_RUN_STATUSES, retry_step

STEP_NAMES = {"build": "Build", "deploy": "Deploy", "check": "Check pods"}
DOING = {"build": "Building", "deploy": "Deploying", "check": "Waiting for pods"}
DONE = {"build": "Built", "deploy": "Deployed", "check": "All pods are ready"}


def took(start, end):
    """"7 min 58 s" between two times, or "" when either is missing."""
    if start is None or end is None:
        return ""
    minutes, seconds = divmod(max(0, int((end - start).total_seconds())), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"


def _items(step_runs):
    """{step run id: [{"text", "status"}]}: the images, deploys or pod checks
    behind each step run. One query per kind, however many step runs."""
    items: dict = {step_run.id: [] for step_run in step_runs}
    batches = {s.batch_id: s.id for s in step_runs if s.batch_id}
    deploys = {s.deployment_run_id: s.id for s in step_runs if s.deployment_run_id}
    checks = {s.pod_check_id: s.id for s in step_runs if s.pod_check_id}
    if batches:
        for image in (
            ImageBuild.query.filter(ImageBuild.batch_id.in_(batches))
            .options(joinedload(ImageBuild.builder))
            .order_by(ImageBuild.queue_position, ImageBuild.created_at)
        ):
            items[batches[image.batch_id]].append({"text": image.builder_label, "status": image.status})
    if deploys:
        for execution in (
            DeploymentExecution.query.filter(DeploymentExecution.run_id.in_(deploys))
            .options(joinedload(DeploymentExecution.manifest), joinedload(DeploymentExecution.server))
            .order_by(DeploymentExecution.created_at)
        ):
            text = f"{execution.manifest_label} on {execution.server_label}"
            items[deploys[execution.run_id]].append({"text": text, "status": execution.status})
    if checks:
        for result in (
            PodCheckResult.query.filter(PodCheckResult.check_id.in_(checks))
            .options(joinedload(PodCheckResult.manifest), joinedload(PodCheckResult.server))
            .order_by(PodCheckResult.created_at)
        ):
            text = f"{result.manifest_label} on {result.server_label}: {result.message or 'Checking...'}"
            items[checks[result.check_id]].append({"text": text, "status": result.status})
    return items


def _reason(step_run, items):
    """One sentence on why a step failed."""
    if step_run.error:
        return step_run.error
    failed = [item["text"] for item in items if item["status"] == "failed"]
    if not failed:
        return (step_run.pod_check and step_run.pod_check.error) or "The step failed."
    more = f" and {len(failed) - 1} more" if len(failed) > 1 else ""
    if step_run.step_type == "check":
        return failed[0] + (f" ({len(failed) - 1} more not ready)" if more else "")
    return f"{failed[0]}{more} failed to {'build' if step_run.step_type == 'build' else 'deploy'}."


def _title(step_run):
    if step_run.status == "success":
        version = step_run.batch.full_version_string if step_run.batch else None
        return f"{DONE[step_run.step_type]} {version}" if version else DONE[step_run.step_type]
    return {
        "failed": "Failed",
        "awaiting_review": "Waiting for review",
        "kept": "Not run again",
    }.get(step_run.status, DOING[step_run.step_type])


def _link(step_run):
    if step_run.batch_id:
        return {"label": "View build", "url": url_for("images.list_images")}
    if step_run.deployment_run_id:
        return {"label": "View deployment", "url": url_for("deployment_runs.detail", run_id=step_run.deployment_run_id)}
    return None


def _headline(run, steps):
    def name(step):
        return f"step {step['number']}, {STEP_NAMES[step['type']]}"

    failed = [step for step in steps if step["status"] == "failed"]
    if run.status == "success":
        ran = [step for step in steps if step["status"] == "success"]
        if run.retry_of_id and ran:
            return f"Finished from step {ran[0]['number']} on"
        return f"Finished, all {len(ran)} steps worked" if len(ran) > 1 else "Finished, its step worked" if ran else "Finished"
    if run.status == "failed":
        return f"Stopped at {name(failed[0])}" if failed else "Stopped"
    if run.status == "completed_with_failures":
        return f"Finished, but {name(failed[0])}, failed" if len(failed) == 1 else f"Finished, but {len(failed)} steps failed"
    if run.status == "running":
        now = next((step for step in steps if step["status"] in ("running", "awaiting_review")), None)
        if now:
            return f"Waiting for review at step {now['number']}" if now["status"] == "awaiting_review" else f"Running {name(now)}"
        return "Running"
    return {"queued": "About to start", "waiting": "Waiting its turn", "skipped": "Skipped"}.get(run.status, run.status)


def describe_runs(runs, line, details=False):
    """One dict per run. `line` is the workflow's steps now: they stand in for
    the steps a run hasn't reached, as long as the ones it did reach are still
    the same. With `details`, every step lists what it worked on; without,
    only failed ones are looked up (for the reason)."""
    step_runs: dict = {run.id: [] for run in runs}
    for step_run in (
        WorkflowStepRun.query.filter(WorkflowStepRun.workflow_run_id.in_(step_runs))
        .options(joinedload(WorkflowStepRun.batch), joinedload(WorkflowStepRun.pod_check))
        .order_by(WorkflowStepRun.step_order, WorkflowStepRun.created_at)
    ):
        step_runs[step_run.workflow_run_id].append(step_run)
    items = _items([s for rows in step_runs.values() for s in rows if details or s.status == "failed"])
    retries = {run.retry_of_id: run for run in WorkflowRun.query.filter(WorkflowRun.retry_of_id.in_(step_runs))}

    described = []
    for run in runs:
        rows = step_runs[run.id]
        steps = [
            {
                "id": str(row.id),
                "step_id": str(row.workflow_step_id) if row.workflow_step_id else None,
                "number": number,
                "type": row.step_type,
                "status": row.status,
                "title": _title(row),
                "error": row.error,
                "reason": _reason(row, items[row.id]) if row.status == "failed" else None,
                "items": items.get(row.id, []),
                "link": _link(row),
                "took": took(row.started_at, row.finished_at) if row.status in ("success", "failed") else "",
            }
            for number, row in enumerate(rows, 1)
        ]
        unfinished = run.status == "failed" or run.status in ACTIVE_RUN_STATUSES or run.status == "skipped"
        if unfinished and [row.workflow_step_id for row in rows] == [step.id for step in line[: len(rows)]]:
            steps += [
                {"id": None, "step_id": str(step.id), "number": number, "type": step.step_type, "status": "todo",
                 "title": "Not reached", "items": []}
                for number, step in enumerate(line[len(rows):], len(rows) + 1)
            ]
        failed = next((step for step in steps if step["status"] == "failed"), None)
        described.append(
            {
                "run": run,
                "steps": steps,
                "headline": _headline(run, steps),
                "failed": failed,
                "took": took(run.started_at, run.finished_at),
                "retried_by": retries.get(run.id),
                "can_retry": run.id not in retries and retry_step(run, rows, line) is not None,
                "reviewing": any(step["status"] == "awaiting_review" for step in steps),
            }
        )
    return described


def snapshot(described):
    """Changes whenever the run page would look different: its poll compares
    this and re-fetches the page."""
    run, retry = described["run"], described["retried_by"]
    state = [run.status, described["steps"], str(retry.id) if retry else None]
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def step_picks(line):
    """{step id: "Checkout, docs-site"}: what each step is set to work on now."""
    groups: dict = {}
    for row in WorkflowStepGroup.query.filter(WorkflowStepGroup.workflow_step_id.in_([step.id for step in line])):
        groups.setdefault(row.workflow_step_id, []).append(row.group_name)
    return {
        str(step.id): ", ".join(
            sorted(groups.get(step.id, []))
            + sorted(item.name for item in (step.selected_builders if step.step_type == "build" else step.selected_manifests))
        )
        for step in line
    }


def retry_versions(line, step_id):
    """The images the next deploy would use when running again from this step
    (["checkout-api 2.8.0"]): always each Builder's newest build, which may
    be newer than the failed run's. Empty when a build comes first."""
    ahead = line[[str(step.id) for step in line].index(step_id):]
    step = next((step for step in ahead if step.step_type in ("build", "deploy")), None)
    if step is None or step.step_type == "build":
        return []
    images: dict = {}
    for manifest in resolve_step_manifests(step):
        try:
            _yaml, versions = resolve_manifest(manifest)
        except UnresolvedPlaceholderError:
            continue  # the deploy itself will say what's wrong
        for ref in versions.values():
            repository, tag = split_image_ref(ref)
            images[f"{repository.rsplit('/', 1)[-1]} {tag}"] = True
    return list(images)
