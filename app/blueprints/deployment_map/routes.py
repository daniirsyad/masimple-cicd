import hashlib

from flask import abort, render_template, url_for
from flask_login import current_user
from sqlalchemy.orm import selectinload

from app.blueprints.deployment_map import deployment_map_bp
from app.extensions import db
from app.models import BuildBatch, DeploymentExecution, DeploymentManifest, DeploymentServer, User
from app.services.deployment.cluster_map import read_cluster, shapes_for
from app.services.deployment.helpers import KUBE_CONNECTION_TYPE
from app.services.deployment.releases import app_choices, what_runs
from app.services.deployment.resolver import short_version, version_parts
from app.services.deployment.worker import current_deployments_for
from app.utils.decorators import permission_required
from app.utils.timezone import time_ago


def _deployed():
    """{server id: [execution]} of what is deployed now, stopped apps left out."""
    ids = [manifest_id for (manifest_id,) in db.session.query(DeploymentManifest.id)]
    by_server: dict = {}
    for execution in current_deployments_for(ids).values():
        if execution.run.action != "stop":
            by_server.setdefault(execution.server_id, []).append(execution)
    return by_server


def _snapshot():
    """Changes when a deploy starts or ends, or a new build could be offered."""
    going = [
        f"{row.id}{row.status}"
        for row in db.session.query(DeploymentExecution.id, DeploymentExecution.status)
        .filter(DeploymentExecution.status.in_(("queued", "running")))
        .order_by(DeploymentExecution.id)
    ]
    last = db.session.query(db.func.max(DeploymentExecution.finished_at)).scalar()
    batch = db.session.query(BuildBatch.id, BuildBatch.status).order_by(BuildBatch.created_at.desc()).first()
    return hashlib.sha1(repr((going, last, batch and tuple(map(str, batch)))).encode()).hexdigest()


def _version(execution):
    """The one version an app runs, when its images agree on one."""
    versions = {short_version(ref) for ref in version_parts(execution.resolved_version_string).values()} - {None, ""}
    return versions.pop() if len(versions) == 1 else ""


def _restart(manifest, parts, on):
    """What Restart would do: it acts on every target server the app is
    deployed on. A YAML app is deployed again as its manifest is now, so it
    also moves to the newest build; a Helm release only gets new pods."""
    late = [part.target for part in parts if part.target and part.target.id != part.build.id]
    newest = max(late, key=lambda build: build.created_at, default=None)
    return {
        "servers": sorted(server.name for server in manifest.target_servers if server.id in on),
        "rolling": manifest.is_helm,
        "to": short_version(newest.image_tag) if newest and not manifest.is_helm else None,
    }


def _card(execution, manifest, parts, running, busy, by, restart):
    may_act = manifest.is_accessible_to(current_user) and all(
        server.is_accessible_to(current_user) for server in manifest.target_servers
    )
    behind = max((running.behind(part) for part in parts), default=0)
    late = [part for part in parts if part.target and part.target.id != part.build.id]
    target = max((part.target for part in late), key=lambda build: build.created_at, default=None)
    newest = max((part.build for part in parts), key=lambda build: build.created_at, default=None)
    pinned = any(part.binding is not None and part.binding.pinned_image_build_id for part in parts)
    update = None
    if target and may_act and manifest.is_active and current_user.has_permission("deployment.update"):
        # The same confirm as Releases, which names every server it would touch.
        update = {
            "to": short_version(target.image_tag),
            "url": url_for("releases.confirm_move", app=target.version_id, manifest_ids=manifest.id, **{"from": "map"}),
        }
    return {
        "id": f"{execution.server_id}/{manifest.id}",
        "manifest": str(manifest.id),
        "name": manifest.name,
        "version": short_version(newest.image_tag) if newest else _version(execution),
        "behind": 0 if pinned else behind,
        "kept": pinned and bool(behind),
        "missing": execution.live_status == "missing",
        "busy": (manifest.id, execution.server_id) in busy,
        "deployed": f"{time_ago(execution.finished_at or execution.created_at)}"
        + (f" by {by}" if by else ""),
        # The same app elsewhere: the same manifest, or one that runs the same Builder's images.
        "same": [str(manifest.id), *sorted({str(part.build.builder_id) for part in parts})],
        "update": update,
        "restart": restart if may_act and restart["servers"] and current_user.has_permission("deployment.restart") else None,
        "canCheck": may_act and current_user.has_permission("deployment.check"),
    }


@deployment_map_bp.route("/")
@permission_required("deployment_pod.view")
def index():
    servers = [
        server
        for server in DeploymentServer.query.filter_by(is_active=True)
        .options(selectinload(DeploymentServer.allowed_roles))
        .order_by(DeploymentServer.name)
        if server.is_accessible_to(current_user)
    ]
    deployed = _deployed()
    people = {user_id: username for user_id, username in db.session.query(User.id, User.username)}
    running = what_runs(*(version.id for version in app_choices()))
    manifests = {
        manifest.id: manifest
        for manifest in DeploymentManifest.query.options(
            selectinload(DeploymentManifest.target_servers).selectinload(DeploymentServer.allowed_roles),
            selectinload(DeploymentManifest.allowed_users),
        )
    }
    parts: dict = {}
    for part in running.parts:
        parts.setdefault((part.manifest.id, part.server.id), []).append(part)
    busy = {
        tuple(row)
        for row in db.session.query(DeploymentExecution.manifest_id, DeploymentExecution.server_id).filter(
            DeploymentExecution.status.in_(("queued", "running"))
        )
    }
    on: dict = {}  # manifest id -> the servers it is deployed on
    for server_id, executions in deployed.items():
        for execution in executions:
            on.setdefault(execution.manifest_id, set()).add(server_id)
    clusters = []
    for server in servers:
        executions = deployed.get(server.id, [])
        shapes = shapes_for(executions)
        cards = []
        for execution in executions:
            manifest = manifests[execution.manifest_id]
            everywhere = [part for s in manifest.target_servers for part in parts.get((manifest.id, s.id), [])]
            card = _card(
                execution, manifest, parts.get((manifest.id, server.id), []), running, busy,
                people.get(execution.run.triggered_by), _restart(manifest, everywhere, on[manifest.id]),
            )
            shape = shapes[execution.id]
            card["namespace"] = shape.namespace
            card["workloads"] = [name for _kind, name, _namespace in shape.workloads]
            cards.append(card)
        cards.sort(key=lambda card: card["name"].lower())
        clusters.append({
            "id": str(server.id),
            "name": server.name,
            "liveUrl": url_for("deployment_map.live", server_id=server.id),
            "podsUrl": url_for("deployment_pods.list_pods", server_id=server.id)
            if server.connection_type == KUBE_CONNECTION_TYPE else None,
            "cards": cards,
        })
    return render_template("deployment_map/index.html", clusters=clusters, snapshot=_snapshot())


@deployment_map_bp.route("/status")
@permission_required("deployment_pod.view")
def status():
    return {"snapshot": _snapshot()}


@deployment_map_bp.route("/<uuid:server_id>/live")
@permission_required("deployment_pod.view")
def live(server_id):
    """One cluster's pods, read now. `waiting`: another request is reading it."""
    server = DeploymentServer.query.get_or_404(server_id)
    if not server.is_accessible_to(current_user):
        abort(403)
    answer = read_cluster(server, _deployed().get(server.id, []))
    return answer if answer is not None else {"waiting": True}
