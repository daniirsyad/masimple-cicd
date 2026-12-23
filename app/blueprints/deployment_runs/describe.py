"""Deployment runs as sentences: "Updated checkout from 2.7.4 to 2.8.0 on staging"."""
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import aliased, joinedload

from app.extensions import db
from app.models import (
    DeploymentExecution,
    DeploymentManifest,
    DeploymentRun,
    DeploymentServer,
    Workflow,
    WorkflowRun,
    WorkflowStepRun,
)
from app.services.deployment.resolver import HELM_CHART_VERSION_KEY, short_version, version_parts
from app.utils.status_words import failure_line
from app.utils.timezone import to_local, took

# action -> (done, going on, what failed)
VERBS = {
    "deploy": ("Deployed", "Deploying", "deploy"),
    "update": ("Updated", "Updating", "update"),
    "restart": ("Restarted", "Restarting", "restart"),
    "stop": ("Stopped", "Stopping", "stop"),
    "detect": ("Found", "Looking for", "find"),
}
FAILED_STATUSES = ("failed", "partial_failure")


def names(items):
    """"a", "a and b", "a, b and c" - each once, in order."""
    items = list(dict.fromkeys(items))
    return " and ".join([", ".join(items[:-1]), items[-1]]) if len(items) > 1 else "".join(items)


def versions_of(version_string):
    """"2.8.0", or "2.8.0 and 1.4.1" when the manifest runs several images. The
    chart's version stands in only when there are no images."""
    parts = version_parts(version_string)
    chart = parts.pop(HELM_CHART_VERSION_KEY, None)
    return names(short_version(ref) for ref in parts.values()) or (chart and f"chart {chart.rpartition('@')[2]}") or None


def _before(execution_ids):
    """{execution id: version string that was running there before it}. Absent
    when nothing was (first deploy, or stopped)."""
    if not execution_ids:
        return {}
    earlier = aliased(DeploymentExecution)
    previous_id = (
        select(earlier.id)
        .where(
            earlier.manifest_id == DeploymentExecution.manifest_id,
            earlier.server_id == DeploymentExecution.server_id,
            earlier.status == "success",
            earlier.created_at < DeploymentExecution.created_at,
        )
        .order_by(earlier.created_at.desc())
        .limit(1)
        .correlate(DeploymentExecution)
        .scalar_subquery()
    )
    previous = dict(
        db.session.query(DeploymentExecution.id, previous_id).filter(DeploymentExecution.id.in_(execution_ids)).all()
    )
    found = {
        row.id: row.resolved_version_string or ""
        for row in db.session.query(DeploymentExecution.id, DeploymentExecution.resolved_version_string)
        .join(DeploymentRun, DeploymentExecution.run_id == DeploymentRun.id)
        .filter(DeploymentExecution.id.in_([i for i in previous.values() if i]), DeploymentRun.action != "stop")
    }
    return {execution_id: found[old] for execution_id, old in previous.items() if old in found}


def _workflows(run_ids, user):
    """{run id: the workflow that started it}, named only to who may see it."""
    steps = WorkflowStepRun.query.filter(WorkflowStepRun.deployment_run_id.in_(run_ids)).options(
        joinedload(WorkflowStepRun.run).joinedload(WorkflowRun.workflow).selectinload(Workflow.allowed_roles)
    )
    return {
        step.deployment_run_id: f"{step.run.workflow_label} workflow" if step.run.is_accessible_to(user) else "a workflow"
        for step in steps
    }


def describe_runs(runs, user):
    """One dict per run, in the same number of queries however many runs."""
    run_ids = [run.id for run in runs]
    if not run_ids:
        return []
    executions: dict = {run_id: [] for run_id in run_ids}
    for execution in (
        DeploymentExecution.query.filter(DeploymentExecution.run_id.in_(run_ids))
        .options(
            joinedload(DeploymentExecution.manifest).load_only(DeploymentManifest.id, DeploymentManifest.name),
            joinedload(DeploymentExecution.server).load_only(DeploymentServer.id, DeploymentServer.name),
        )
        .order_by(DeploymentExecution.created_at)
    ):
        executions[execution.run_id].append(execution)
    everything = [execution for group in executions.values() for execution in group]
    before = _before([execution.id for execution in everything])
    logs = dict(
        db.session.query(DeploymentExecution.id, DeploymentExecution.log)
        .filter(DeploymentExecution.id.in_([e.id for e in everything if e.status == "failed"]))
        .all()
    )
    workflows = _workflows(run_ids, user)
    return [_describe(run, executions[run.id], before, logs, workflows.get(run.id)) for run in runs]


def _describe(run, executions, before, logs, workflow):
    old = [versions_of(before[e.id]) for e in executions if e.id in before]
    new = [versions_of(e.resolved_version_string) for e in executions]
    old_versions, new_versions = {v for v in old if v}, {v for v in new if v}
    # One version for the whole run goes in the sentence; several are listed per manifest.
    was = next(iter(old_versions)) if len(old_versions) == 1 else None
    now = next(iter(new_versions)) if len(new_versions) == 1 else None
    changed = bool(old_versions) and bool(new_versions) and old_versions != new_versions

    kind = "update" if run.action == "deploy" and changed else run.action
    done, doing, failing = VERBS.get(kind, (run.action.capitalize(), run.action.capitalize(), run.action))
    failed = run.status in FAILED_STATUSES
    if failed:
        verb = f"Couldn't {failing}"
    elif run.status in ("queued", "running"):
        verb = doing if run.status == "running" else f"Waiting to {failing}"
    else:
        verb = done

    version = ""
    if run.action != "stop":
        if changed and now:
            version = (f"from {was} " if was else "") + f"to {now}"
        elif now and run.action != "restart":
            version = f"{now} again" if old_versions and run.action == "deploy" and not failed else now
    manifests = names(e.manifest_label for e in executions)
    servers = names(e.server_label for e in executions)
    started = [e.started_at for e in executions if e.started_at]
    finished = [e.finished_at for e in executions if e.finished_at]
    return {
        "run": run,
        "verb": verb,
        "name": run.group_name or manifests or "a manifest",
        "version": version,
        "place": ("already running on " if run.action == "detect" else "on ") + servers if servers else "",
        # A group, or manifests on different versions: which got what.
        "parts": list(dict.fromkeys(
            " ".join(filter(None, [e.manifest_label, versions_of(e.resolved_version_string)])) for e in executions
        )) if run.group_name or len(new_versions) > 1 else [],
        "failed": failed,
        "reasons": [
            {
                "where": f"{e.manifest_label} on {e.server_label}" if len(executions) > 1 else None,
                "why": failure_line(logs.get(e.id)),
                "before": versions_of(before.get(e.id)) if run.action != "stop" else None,
            }
            for e in executions if e.status == "failed"
        ],
        "by": workflow or (run.triggerer.username if run.triggerer else None),
        "took": took(min(started), max(finished)) if started and finished and run.status not in ("queued", "running") else "",
        "repeats": [],
    }


def sentence(item):
    return " ".join(filter(None, [item["verb"], item["name"], item["version"], item["place"]]))


def by_day(items):
    """[(day heading, [items])], newest first. The same thing done again right
    before (three restarts in a row) is folded into one line as `repeats`."""
    today = to_local(datetime.utcnow()).date()
    days: list = []
    for item in items:
        date = to_local(item["run"].created_at).date()
        if date == today:
            label = "Today"
        elif date == today - timedelta(days=1):
            label = "Yesterday"
        else:
            label = f"{date:%A} {date.day} {date:%B}" + ("" if date.year == today.year else f" {date.year}")
        if not days or days[-1][0] != label:
            days.append((label, []))
        listed = days[-1][1]
        if listed and not item["failed"] and item["run"].status == "success" == listed[-1]["run"].status and (
            sentence(item), item["by"]
        ) == (sentence(listed[-1]), listed[-1]["by"]):
            listed[-1]["repeats"].append(item["run"])
        else:
            listed.append(item)
    return days
