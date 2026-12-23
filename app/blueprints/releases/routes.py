import uuid

from flask import Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload, undefer

from app.blueprints.deployment_manifests.routes import back_url, enforce_trigger_access, trigger_deploy
from app.blueprints.releases import releases_bp
from app.extensions import db
from app.models import (
    BuildBatch,
    DeploymentExecution,
    DeploymentManifest,
    ImageBuild,
    ImageBuildCommit,
    Version,
    VersionDocumentation,
)
from app.services.build.worker import get_batch_progress
from app.services.deployment.releases import (
    RELEASED_STATUSES,
    app_choices,
    apply_pins,
    busy_manifest_ids,
    plan_move,
    what_runs,
)
from app.services.deployment.resolver import UnresolvedPlaceholderError, short_version
from app.utils.decorators import permission_required
from app.utils.logger import log_activity
from app.utils.status_words import failure_line

SHOW_STEP = 20
LOG_TAIL_LINES = 100


def _uuid(value):
    try:
        return uuid.UUID(value or "")
    except ValueError:
        return None


def _app_or_404():
    return Version.query.get_or_404(_uuid(request.values.get("app")))


def _manifests():
    ids = [i for i in map(_uuid, request.values.getlist("manifest_ids")) if i]
    return DeploymentManifest.query.filter(DeploymentManifest.id.in_(ids)).order_by(DeploymentManifest.name).all()


def build_live():
    """What the builder is doing now, plus a snapshot of everything that
    changes this page: js/history-live.js polls it and refreshes on a change."""
    running = ImageBuild.query.filter_by(status="running").options(undefer(ImageBuild.build_log)).first()
    queued = ImageBuild.query.filter_by(status="queued").count()
    newest = db.session.query(BuildBatch.id, BuildBatch.status).order_by(BuildBatch.created_at.desc()).first()
    deploys = [
        str(row.id)
        for row in db.session.query(DeploymentExecution.id)
        .filter(DeploymentExecution.status.in_(("queued", "running")))
        .order_by(DeploymentExecution.id)
    ]
    text, log = "Nothing is building.", ""
    if running is not None:
        progress = get_batch_progress(running.batch_id)
        text = f"Building {running.batch.version_label} {running.batch.short_version or ''}".strip()
        if progress["total"] > 1:
            text += f", {progress['finished']} of {progress['total']} images done"
        log = "\n".join((running.build_log or "").splitlines()[-LOG_TAIL_LINES:])
    if queued:
        text += f" {queued} more waiting." if running is None else f", {queued} more waiting"
    return {
        "busy": running is not None,
        "text": text,
        "log": log,
        "snapshot": "|".join([str(running and running.id), str(queued), *(str(v) for v in newest or ()), *deploys]),
    }


def _may_move(manifests):
    return all(m.is_accessible_to(current_user) for m in manifests) and all(
        server.is_accessible_to(current_user) for m in manifests for server in m.target_servers
    )


def _flags(running):
    """{batch id: [flag group]}: the servers running each release. Servers
    running it through the same manifests share a group, and its button."""
    releases_on: dict = {}
    for part in running.parts:
        releases_on.setdefault(part.server.id, set()).add(part.build.batch_id)

    spots: dict = {}
    for part in running.parts:
        spots.setdefault((part.build.batch_id, part.server.id), []).append(part)

    busy = busy_manifest_ids() if spots else set()
    groups: dict = {}
    for (batch_id, server_id), parts in spots.items():
        manifests = list(dict.fromkeys(part.manifest for part in parts))
        late = [part for part in parts if part.target and part.target.id != part.build.id]
        group = groups.setdefault(batch_id, {}).setdefault(frozenset(m.id for m in manifests), {
            "servers": [],
            "manifests": manifests,
            "busy": any(m.id in busy for m in manifests),
            "behind": max(running.behind(part) for part in parts),
            "target": max((part.target for part in late), key=lambda b: b.created_at, default=None),
            "older": bool(late) and all(part.target.created_at < part.build.created_at for part in late),
            "kept": next((
                short_version(part.target.image_tag) for part in parts
                if part.target and part.binding.pinned_image_build_id
            ), None),
            "may_move": _may_move(manifests),
        })
        group["servers"].append({
            "name": parts[0].server.name,
            "missing": any(part.execution.live_status == "missing" for part in parts),
            # Only named when the server runs several releases of this app at once.
            "only": sorted({part.binding.builder.name if part.binding else part.manifest.name for part in parts})
            if len(releases_on[server_id]) > 1 else [],
        })
    for by_manifests in groups.values():
        for group in by_manifests.values():
            names = {server["name"] for server in group["servers"]}
            group["also"] = sorted({s.name for m in group["manifests"] for s in m.target_servers} - names)
            if group["target"]:
                group["target_version"] = short_version(group["target"].image_tag)
    return {batch_id: list(by_manifests.values()) for batch_id, by_manifests in groups.items()}


def _moves(running, batch):
    """The "Go back to 2.7.3 on production" choices for one release: one per
    set of servers whose app would change."""
    by_server: dict = {}
    for part in running.parts:
        if part.binding is not None and part.manifest.is_active:
            by_server.setdefault(part.server, []).append(part)
    choices: dict = {}
    for parts in by_server.values():
        pairs = [(part, running.as_of(part.binding.builder_id, batch.created_at)) for part in parts]
        moved = [(part, build) for part, build in pairs if build is not None and build.id != part.build.id]
        manifests = list(dict.fromkeys(part.manifest for part in parts))
        if not moved or not _may_move(manifests):
            continue
        choices[frozenset(m.id for m in manifests)] = {
            "manifests": manifests,
            "servers": sorted({server.name for m in manifests for server in m.target_servers}),
            "back": all(build.created_at < part.build.created_at for part, build in moved),
        }
    return list(choices.values())


def _releases(version, running, flags, show):
    """The line's entries, newest first: the first `show` releases, older ones
    a server still runs, and how many were left out between them."""
    batches = (
        db.session.query(BuildBatch.id, BuildBatch.status, BuildBatch.created_at)
        .filter(BuildBatch.version_id == version.id)
        .order_by(BuildBatch.created_at.desc())
        .all()
    )
    released = [batch for batch in batches if batch.status in RELEASED_STATUSES]
    failed = [batch for batch in batches if batch.status == "failed"]
    shown = [batch.id for index, batch in enumerate(released) if index < show or batch.id in flags]

    # A failed build uses no version number, so it belongs to the next release that worked.
    tries = {}
    for index, batch in enumerate(released):
        since = released[index + 1].created_at if index + 1 < len(released) else None
        tries[batch.id] = sum(1 for f in failed if f.created_at < batch.created_at and (since is None or f.created_at > since))
    newest_at = released[0].created_at if released else None
    failed_since = [f.id for f in failed if newest_at is None or f.created_at > newest_at]
    going = [b.id for b in batches if b.status in ("queued", "running")]

    rows = {
        batch.id: batch
        for batch in BuildBatch.query.filter(BuildBatch.id.in_([*shown, *going])).options(
            joinedload(BuildBatch.requester),
            selectinload(BuildBatch.documentation).selectinload(VersionDocumentation.objects),
        )
    }
    images: dict = {batch_id: [] for batch_id in rows}
    for image in (
        ImageBuild.query.filter(ImageBuild.batch_id.in_(shown))
        .options(joinedload(ImageBuild.builder))
        .order_by(ImageBuild.created_at)
    ):
        images[image.batch_id].append(image)
    commits: dict = {batch_id: {} for batch_id in rows}
    for commit, batch_id in (
        db.session.query(ImageBuildCommit, ImageBuild.batch_id)
        .join(ImageBuild, ImageBuildCommit.image_build_id == ImageBuild.id)
        .filter(ImageBuild.batch_id.in_(shown))
        .order_by(ImageBuildCommit.committed_at.desc())
    ):
        commits[batch_id][commit.sha] = commit

    can_move = current_user.has_permission("deployment.update") and current_user.has_permission("deployment_manifest.manage")
    entries, left_out, reached = [], 0, False
    for batch in released:
        if batch.id not in rows:
            left_out += 1
            continue
        if left_out:
            entries.append({"gap": left_out})
            left_out = 0
        reached = reached or batch.id in flags
        row = rows[batch.id]
        entries.append({
            "batch": row,
            "doc": row.documentation,
            "images": images[batch.id],
            "commits": list(commits[batch.id].values()),
            "tries": tries[batch.id],
            "flags": flags.get(batch.id, []),
            "moves": _moves(running, batch) if can_move else [],
            # Newer than anything a server runs: this part of the line is dotted.
            "ahead": bool(flags) and not reached,
        })
    failure = None
    if failed_since:
        image = (
            ImageBuild.query.filter_by(batch_id=failed_since[0], status="failed")
            .options(undefer(ImageBuild.build_log), joinedload(ImageBuild.builder))
            .first()
        )
        failure = {
            "count": len(failed_since),
            "when": next(f.created_at for f in failed if f.id == failed_since[0]),
            "image": image,
            "why": failure_line(image.build_log) if image else None,
        }
    return {
        "entries": entries,
        "older": left_out,
        "failure": failure,
        "going": [rows[batch_id] for batch_id in going],
    }


@releases_bp.route("/")
@permission_required("image.view")
def index():
    apps = app_choices()
    wanted = _uuid(request.args.get("app"))
    version = next((a for a in apps if a.id == wanted), None) or (Version.query.get(wanted) if wanted else None)
    version = version or (apps[0] if apps else None)
    if version is not None and version not in apps:
        apps.append(version)  # an archived app, opened by its link
    context = {}
    show = max(SHOW_STEP, request.args.get("show", SHOW_STEP, type=int))
    if version is not None:
        running = what_runs(version.id)
        context = _releases(version, running, _flags(running), show)
    return render_template(
        "releases/index.html", apps=apps, version=version, live=build_live(), show=show, step=SHOW_STEP, **context
    )


@releases_bp.route("/status")
@permission_required("image.view")
def status():
    return build_live()


@releases_bp.route("/builds/<uuid:image_id>/log")
@permission_required("image.view")
def build_log(image_id):
    log = db.session.execute(select(ImageBuild.build_log).where(ImageBuild.id == image_id)).first()
    if log is None:
        abort(404)
    return Response(log[0] or "This build has no log.", mimetype="text/plain")


def _planned(version):
    """(manifests, batch or None, Move) for the dialog and the button in it."""
    manifests = _manifests()
    if not manifests:
        abort(404)
    enforce_trigger_access(manifests)
    batch = None
    if request.values.get("batch"):
        batch = BuildBatch.query.filter_by(id=_uuid(request.values["batch"]), version_id=version.id).first_or_404()
    move = plan_move(manifests, version.id, batch)
    if move.changes_pins and batch is not None and not current_user.has_permission("deployment_manifest.manage"):
        abort(403, description="Keeping a server on a chosen version changes its manifest, which you can't edit.")
    return manifests, batch, move


@releases_bp.route("/move")
@permission_required("deployment.update")
def confirm_move():
    """The confirm dialog's contents (loaded into it by htmx)."""
    version = _app_or_404()
    try:
        manifests, batch, move = _planned(version)
    except UnresolvedPlaceholderError as exc:
        return render_template("releases/_move.html", error=str(exc))
    return render_template("releases/_move.html", version=version, manifests=manifests, batch=batch, move=move)


@releases_bp.route("/move", methods=["POST"])
@permission_required("deployment.update")
def move():
    version = _app_or_404()
    back = back_url(url_for("releases.index", app=version.id))
    try:
        manifests, batch, planned = _planned(version)
    except UnresolvedPlaceholderError as exc:
        flash(str(exc), "error")
        return redirect(back)
    if batch is not None:
        # Committed together with the queued deploy; a refused one drops them.
        apply_pins(planned.pins)
    verb = f"move to {version.name} {batch.short_version}" if batch is not None else "update"
    return trigger_deploy(
        manifests, "TRIGGER_DEPLOYMENT_UPDATE", verb, "Pick at least one manifest.", back=back
    )


@releases_bp.route("/follow", methods=["POST"])
@permission_required("deployment_manifest.manage")
def follow_newest():
    """Undoes "kept on this version". Deploys nothing: the update is then offered."""
    version = _app_or_404()
    manifests = _manifests()
    for manifest in manifests:
        for binding in manifest.version_bindings:
            pinned = binding.pinned_image_build
            if pinned is not None and pinned.batch.version_id == version.id:
                binding.pinned_image_build_id = None
    db.session.commit()
    names = ", ".join(manifest.name for manifest in manifests)
    log_activity(
        action="UPDATE_DEPLOYMENT_MANIFEST",
        target_type="deployment_manifest",
        target_id=",".join(str(manifest.id) for manifest in manifests),
        description=f"{names} follows the newest {version.name} build again",
    )
    flash(f"{names} follows the newest {version.name} build again. Nothing was deployed.", "success")
    return redirect(url_for("releases.index", app=version.id))
