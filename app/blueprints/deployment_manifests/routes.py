import json
import uuid

import yaml
from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from markupsafe import Markup
from sqlalchemy.orm import joinedload, selectinload

from app.blueprints.deployment_manifests import deployment_manifests_bp
from app.blueprints.deployment_manifests.forms import DeploymentManifestForm
from app.extensions import db
from app.models import (
    Builder,
    DeploymentExecution,
    DeploymentManifest,
    DeploymentManifestVersionBinding,
    DeploymentServer,
    HelmChartUpload,
    HelmGitChart,
    ImageBuild,
    PodCheck,
    PodCheckResult,
    User,
)
from app.models.workflow_step import workflow_step_manifests
from app.services.deployment.detect import detect as detect_on_server
from app.services.deployment.detect import mark_detected
from app.services.deployment.detect import public as public_detect_result
from app.services.deployment.helm import (
    ChartArchiveError,
    HelmChart,
    HelmError,
    add_chart_upload,
    decode_credentials,
    encode_credentials,
    load_chart_upload,
    show_values,
    stored_chart_upload,
)
from app.services.deployment.helm_git import helm_chart_from_git
from app.services.deployment.helpers import KUBE_CONNECTION_TYPE
from app.services.deployment.image_slots import apply_image_slots, find_image_slots
from app.services.deployment.pod_check import WAIT_CHOICES as POD_CHECK_WAIT_CHOICES
from app.services.deployment.pod_check import enqueue_pod_check
from app.services.deployment.resolver import UnresolvedPlaceholderError, find_placeholder_keys, resolve_manifest
from app.services.deployment.worker import (
    current_deployments_for,
    enqueue_deployment_run,
    fail_queued_executions,
    get_available_update,
    is_currently_deployed,
)
from app.utils.decorators import permission_required
from app.utils.logger import log_activity

CREATE_PREFIX = "create-manifest-"


def _edit_prefix(manifest_id):
    return f"manifest-{manifest_id}-"


def _parse_uuid(value):
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError):
        return None


def _server_choices(include_servers=None, active=None):
    """Active servers only — plus, if given, `include_servers` (a manifest's
    own currently-targeted servers) so re-submitting its edit form doesn't
    fail WTForms' choice validation, or silently drop a target, just because
    one of them has since been disabled. `active`: the active list, already
    built once for a page with many forms.
    """
    if active is None:
        active = [(str(s.id), s.name) for s in DeploymentServer.query.filter_by(is_active=True).order_by(DeploymentServer.name).all()]
    choices = list(active)
    if include_servers:
        existing_ids = {choice_id for choice_id, _ in choices}
        for server in include_servers:
            if str(server.id) not in existing_ids:
                choices.append((str(server.id), server.name))
    return choices


def _user_choices():
    return [
        (str(u.id), u.full_name or u.username)
        for u in User.query.filter_by(is_active=True).order_by(User.username).all()
    ]


def _builder_choices():
    return [(str(b.id), b.name) for b in Builder.query.filter_by(is_active=True).order_by(Builder.name).all()]


BUILDER_SUCCESSFUL_BUILDS_LIMIT = 20


def _builder_successful_builds():
    """{builder_id: [{id, tag, created_at}, ...]} — the last N successful
    ImageBuilds per Builder, most recent first, for the manifest form's
    per-binding "Pinned Build (optional)" picker (see deployment_manifests.js).
    """
    result = {str(builder_id): [] for (builder_id,) in db.session.query(Builder.id)}
    # One query for all Builders: number each Builder's builds newest first
    # and keep the first N.
    position = (
        db.func.row_number()
        .over(partition_by=ImageBuild.builder_id, order_by=ImageBuild.created_at.desc())
        .label("position")
    )
    ranked = (
        db.session.query(ImageBuild.id, position)
        .filter(ImageBuild.builder_id.isnot(None), ImageBuild.status == "success")
        .subquery()
    )
    # A manifest can be kept on an older build than those (Releases, "Go back
    # to"): it must stay a choice, or saving that manifest's form drops it.
    pinned = db.session.query(DeploymentManifestVersionBinding.pinned_image_build_id).filter(
        DeploymentManifestVersionBinding.pinned_image_build_id.isnot(None)
    )
    builds = (
        ImageBuild.query.join(ranked, ranked.c.id == ImageBuild.id)
        .filter(db.or_(ranked.c.position <= BUILDER_SUCCESSFUL_BUILDS_LIMIT, ImageBuild.id.in_(pinned)))
        .order_by(ImageBuild.builder_id, ranked.c.position)
    )
    for build in builds:
        result[str(build.builder_id)].append(
            {
                "id": str(build.id),
                "tag": build.image_tag,
                "created_at": build.created_at.strftime("%Y-%m-%d %H:%M"),
            }
        )
    return result


def _apply_target_servers(manifest, form):
    selected_ids = {uuid.UUID(sid) for sid in form.server_ids.data}
    manifest.target_servers = DeploymentServer.query.filter(DeploymentServer.id.in_(selected_ids)).all() if selected_ids else []


HELM_FIELDS = ("helm_chart_repo", "helm_chart_name", "helm_chart_version", "helm_release_name", "helm_namespace")


def _has_new_chart_file(form):
    file = form.helm_chart_file.data
    return bool(file and getattr(file, "filename", ""))


def _chart_choice(form):
    """(source, id) from the form's Chart dropdown: ("git", uuid),
    ("upload", uuid), ("repo", None), or (None, None) when nothing usable is
    picked. A new chart file always means "upload" (id None: it's stored on
    save)."""
    if _has_new_chart_file(form):
        return "upload", None
    value = form.chart.data or ""
    if value == "repo":
        return "repo", None
    kind, _, raw_id = value.partition(":")
    chart_id = _parse_uuid(raw_id)
    if kind in ("git", "upload") and chart_id is not None:
        return kind, chart_id
    return None, None


def _chart_value(manifest):
    """The Chart dropdown's value for a saved manifest ("" when its chart
    was deleted, so the form asks for a new one)."""
    if manifest.helm_chart_source == "git":
        return f"git:{manifest.helm_git_chart_id}" if manifest.helm_git_chart_id else ""
    if manifest.helm_chart_source == "upload":
        return f"upload:{manifest.helm_chart_upload_id}" if manifest.helm_chart_upload_id else ""
    return "repo"


def _apply_helm_fields(manifest, form):
    """Everything but a new chart upload, which needs manifest.id — see
    _apply_chart_upload, called after the flush."""
    manifest.source_type = form.source_type.data
    if not manifest.is_helm:
        for field in HELM_FIELDS:
            setattr(manifest, field, None)
        manifest.helm_chart_source = "repo"
        manifest.helm_git_chart = None
        manifest.encrypted_helm_repo_credentials = None
        return
    for field in HELM_FIELDS:
        setattr(manifest, field, (getattr(form, field).data or "").strip())
    source, chart_id = _chart_choice(form)
    manifest.helm_chart_source = source
    with db.session.no_autoflush:  # a new manifest isn't in the session yet
        manifest.helm_git_chart = db.session.get(HelmGitChart, chart_id) if source == "git" else None
    if source != "repo":
        manifest.helm_chart_repo = None
        manifest.encrypted_helm_repo_credentials = None
        if source == "git":
            # The version is whatever Chart.yaml says when it deploys.
            manifest.helm_chart_name, manifest.helm_chart_version = manifest.helm_git_chart.chart_name, None
        # Upload: name/version come from the upload (_apply_chart_upload).
        return
    username = (form.helm_repo_username.data or "").strip()
    # A blank password keeps the stored one; clearing the username removes both.
    password = form.helm_repo_password.data or decode_credentials(manifest.encrypted_helm_repo_credentials).get(
        "password", ""
    )
    manifest.encrypted_helm_repo_credentials = encode_credentials(username, password)


def _apply_chart_upload(manifest, form):
    """Upload source only: stores a newly uploaded archive (checked by
    _helm_form_errors) in the shared charts, or takes the picked one, and
    points the manifest at it."""
    if not manifest.is_helm or manifest.helm_chart_source != "upload":
        manifest.helm_chart_upload = None
        return
    new_upload = getattr(form, "new_chart_upload", None)
    if new_upload:
        info, filename, data = new_upload
        upload = add_chart_upload(data, info, filename)
    else:
        upload = HelmChartUpload.query.get(_chart_choice(form)[1])
    manifest.helm_chart_upload = upload
    manifest.helm_chart_name, manifest.helm_chart_version = upload.chart_name, upload.chart_version


def _chart_options():
    """The Chart dropdown's groups: [(group label, [(value, text, ref), ...])],
    every Git chart (ref: its branch or tag, for the form's status line) and
    uploaded chart, then the URL option."""
    git_charts = HelmGitChart.query.order_by(HelmGitChart.chart_name).all()
    uploads = HelmChartUpload.query.order_by(HelmChartUpload.chart_name, HelmChartUpload.uploaded_at.desc()).all()
    return [
        ("From Git", [
            (f"git:{chart.id}", f"{chart.chart_name}, from {chart.repository_name}, {chart.where}", chart.git_ref)
            for chart in git_charts
        ]),
        ("Uploaded", [
            (f"upload:{upload.id}", f"{upload.label} ({upload.filename}, uploaded {upload.uploaded_at:%Y-%m-%d %H:%M} UTC)", "")
            for upload in uploads
        ]),
        ("Other", [("repo", "A chart repository URL…", "")]),
    ]


def _check_chart_choice(form):
    """A new file must be a packaged chart, and a version already uploaded
    can't come back with different contents (a version always means one
    exact chart). Without one, the picked chart must exist. Returns True if
    there were errors."""
    if _has_new_chart_file(form):
        try:
            data, info = load_chart_upload(form.helm_chart_file.data.read())
            stored_chart_upload(info)
        except ChartArchiveError as exc:
            form.helm_chart_file.errors = [*form.helm_chart_file.errors, str(exc)]
            return True
        form.new_chart_upload = (info, form.helm_chart_file.data.filename, data)
        return False

    source, chart_id = _chart_choice(form)
    model = {"git": HelmGitChart, "upload": HelmChartUpload}.get(source)
    if source == "repo" or (model is not None and model.query.get(chart_id) is not None):
        return False
    form.chart.errors = [*form.chart.errors, "Choose a chart, or upload a chart file (.tgz or .zip)."]
    return True


def _helm_form_errors(form, manifest=None):
    """Checks that need the database, run after form.validate(). Adds the
    errors to the form and returns True if there were any."""
    has_errors = False
    if form.source_type.data == "helm":
        has_errors = _check_chart_choice(form) or has_errors
    if form.source_type.data == "helm":
        selected_ids = {uuid.UUID(sid) for sid in form.server_ids.data}
        not_kube = DeploymentServer.query.filter(
            DeploymentServer.id.in_(selected_ids), DeploymentServer.connection_type != KUBE_CONNECTION_TYPE
        ).all()
        if not_kube:
            names = ", ".join(server.name for server in not_kube)
            form.server_ids.errors = [*form.server_ids.errors, f"Helm charts need a Kubernetes server: {names} is not one."]
            has_errors = True

    if manifest is not None and any(is_currently_deployed(manifest.id, server.id) for server in manifest.target_servers):
        # Changing these would install a second release (or switch to
        # kubectl) and orphan the one that's running.
        # The error goes on the field that changed, so its step/tab is marked.
        if form.source_type.data != manifest.source_type:
            changed = [(form.source_type, "type")]
        elif manifest.is_helm:
            changed = [
                (field, label)
                for field, label, current in (
                    (form.helm_release_name, "release name", manifest.helm_release_name),
                    (form.helm_namespace, "namespace", manifest.helm_namespace),
                )
                if (field.data or "").strip() != current
            ]
        else:
            changed = []
        for field, label in changed:
            field.errors = [*field.errors, f"Stop this manifest before changing its {label}."]
            has_errors = True
    return has_errors


def _apply_allowed_users(manifest, form):
    selected_ids = {uuid.UUID(uid) for uid in form.allowed_user_ids.data}
    manifest.allowed_users = User.query.filter(User.id.in_(selected_ids)).all() if selected_ids else []


def _parse_version_bindings():
    """Parallel arrays (binding_key / binding_builder_id / binding_pinned_build_id)
    submitted by the manifest form's dynamic per-placeholder rows — mirrors
    builders.routes._parse_build_args. Rows missing a key or a builder are
    dropped (an incomplete row, e.g. a key with "— Select —" still chosen).
    """
    keys = request.form.getlist("binding_key")
    builder_ids = request.form.getlist("binding_builder_id")
    pinned_ids = request.form.getlist("binding_pinned_build_id")

    bindings = []
    for key, builder_id, pinned_id in zip(keys, builder_ids, pinned_ids):
        key = key.strip()
        builder_uuid = _parse_uuid(builder_id)
        if not key or builder_uuid is None:
            continue
        bindings.append(
            {
                "placeholder_key": key,
                "builder_id": builder_uuid,
                "pinned_image_build_id": _parse_uuid(pinned_id) if pinned_id else None,
            }
        )
    return bindings


def _apply_version_bindings(manifest, bindings):
    # Simple replace-all rather than diffing existing rows — no FK anywhere
    # else references a DeploymentManifestVersionBinding's own id (the
    # resolver looks bindings up fresh by placeholder_key on every deploy),
    # so there's nothing a delete-and-recreate could orphan.
    DeploymentManifestVersionBinding.query.filter_by(manifest_id=manifest.id).delete()
    for binding in bindings:
        db.session.add(DeploymentManifestVersionBinding(manifest_id=manifest.id, **binding))


def _group_name_suggestions():
    return [
        row[0]
        for row in DeploymentManifest.query.with_entities(DeploymentManifest.group_name)
        .filter(DeploymentManifest.group_name.isnot(None))
        .distinct()
        .order_by(DeploymentManifest.group_name)
    ]


def _manifest_current_deployments(manifests, latest):
    """{manifest_id_str: {server_id_str: execution}} for the target servers
    each manifest is *currently deployed* on (is_currently_deployed's rule:
    latest successful execution wasn't a stop). Its keys drive whether a
    row/group shows Deploy, Stop, or both (Restart reuses Stop's set); the
    executions feed the row's "Running on" lights (version, when).
    """
    current = {}
    for manifest in manifests:
        live = {}
        for server in manifest.target_servers:
            execution = latest.get((manifest.id, server.id))
            if execution is not None and execution.run.action != "stop":
                live[str(server.id)] = execution
        current[str(manifest.id)] = live
    return current



def _manifest_delete_impacts(manifests, latest):
    """{manifest_id: text_or_None}: what deleting each one would affect,
    shown in its delete confirm. Nothing blocks the delete. "Still deployed"
    counts every server with a current deployment, not just the current
    target_servers, since those can drift apart after its targets are edited."""
    step_counts = dict(
        db.session.query(workflow_step_manifests.c.manifest_id, db.func.count())
        .group_by(workflow_step_manifests.c.manifest_id)
    )
    impacts = {}
    for manifest in manifests:
        parts = []
        live_servers = sorted(
            (
                execution.server
                for (manifest_id, _), execution in latest.items()
                if manifest_id == manifest.id and execution.server is not None and execution.run.action != "stop"
            ),
            key=lambda server: server.name,
        )
        if live_servers:
            names = ", ".join(server.name for server in live_servers)
            parts.append(
                f"Still deployed on: {names}. It keeps running there, and this app can no longer stop it."
            )
        referencing_steps = step_counts.get(manifest.id, 0)
        if referencing_steps:
            parts.append(f"It will be removed from {referencing_steps} workflow step(s).")
        impacts[manifest.id] = " ".join(parts) or None
    return impacts


def _manifest_update_availability(manifests, manifest_live_servers):
    """{manifest_id_str: [server_id_str, ...]} of servers where a manifest
    is currently deployed AND a newer resolvable version exists — drives
    the "Update" button. Only checked for servers already known to be
    live (nothing to update where nothing's deployed), keeping the
    resolve_manifest() calls this requires bounded to manifests that are
    actually live somewhere.
    """
    result = {}
    for manifest in manifests:
        live_ids = manifest_live_servers.get(str(manifest.id), [])
        if not live_ids:
            continue
        updatable = [
            str(server.id)
            for server in manifest.target_servers
            if str(server.id) in live_ids and get_available_update(manifest, server) is not None
        ]
        if updatable:
            result[str(manifest.id)] = updatable
    return result


def enforce_trigger_access(manifests):
    """Abort 403 if the current user can't act on every selected manifest —
    both the manifest's own allowed_users gate and each of its target
    servers' allowed_roles gate must pass. Two separate checks with
    different empty-list defaults (see DeploymentManifest.is_accessible_to's
    docstring) — deliberately not merged into one.
    """
    if any(not manifest.is_accessible_to(current_user) for manifest in manifests):
        abort(403)
    servers = {server for manifest in manifests for server in manifest.target_servers}
    if any(not server.is_accessible_to(current_user) for server in servers):
        abort(403)


def _manifest_groups(manifests, manifest_live_servers, manifest_updates):
    groups = {}
    ungrouped = []
    for manifest in manifests:
        if manifest.group_name:
            groups.setdefault(manifest.group_name, []).append(manifest)
        else:
            ungrouped.append(manifest)
    # Deploy order within a group is user-configurable (drag-and-drop, see
    # reorder_manifests) — sort by that here rather than the outer
    # name-ordered query, so both the table's row order and a group
    # deploy/stop's execution order stay in sync with what was dragged.
    for manifests_in_group in groups.values():
        manifests_in_group.sort(key=lambda m: (m.order, m.name))

    sorted_groups = []
    for name in sorted(groups, key=str.lower):
        group_manifests = groups[name]
        # Deploy Group hides only once every manifest is live on every one
        # of its target servers; Stop/Restart Group shows as soon as
        # anything in the group is live anywhere (both share that same
        # signal — restarting only ever makes sense where something's
        # already deployed); Update Group shows only where a newer version
        # is actually resolvable. All can show at once mid-rollout.
        can_deploy = any(
            len(manifest_live_servers.get(str(m.id), [])) < len(m.target_servers) for m in group_manifests
        )
        can_stop = any(len(manifest_live_servers.get(str(m.id), [])) > 0 for m in group_manifests)
        has_update = any(len(manifest_updates.get(str(m.id), [])) > 0 for m in group_manifests)
        sorted_groups.append(
            {
                "name": name,
                "manifests": group_manifests,
                "can_deploy": can_deploy,
                "can_stop": can_stop,
                "can_restart": can_stop,
                "has_update": has_update,
            }
        )
    return sorted_groups, ungrouped


def _render_index(create_form=None, open_modal=None, invalid_edit=None):
    if create_form is None:
        create_form = DeploymentManifestForm(prefix=CREATE_PREFIX)
    # Built once here, not again for every manifest's edit form.
    active_servers = _server_choices()
    user_choices = _user_choices()
    create_form.server_ids.choices = active_servers
    create_form.allowed_user_ids.choices = user_choices

    manifests = (
        DeploymentManifest.query.filter_by(is_active=True)
        .options(
            selectinload(DeploymentManifest.target_servers),
            selectinload(DeploymentManifest.allowed_users),
            selectinload(DeploymentManifest.helm_git_chart),
        )
        .order_by(DeploymentManifest.name)
        .all()
    )

    invalid_id, invalid_form = invalid_edit or (None, None)
    edit_forms = {}
    for manifest in manifests:
        if manifest.id == invalid_id:
            invalid_form.server_ids.choices = _server_choices(manifest.target_servers, active_servers)
            invalid_form.allowed_user_ids.choices = user_choices
            edit_forms[manifest.id] = invalid_form
        else:
            form = DeploymentManifestForm(obj=manifest, prefix=_edit_prefix(manifest.id))
            form.server_ids.choices = _server_choices(manifest.target_servers, active_servers)
            form.server_ids.data = [str(server.id) for server in manifest.target_servers]
            form.allowed_user_ids.choices = user_choices
            form.allowed_user_ids.data = [str(user.id) for user in manifest.allowed_users]
            form.helm_repo_username.data = decode_credentials(manifest.encrypted_helm_repo_credentials).get("username", "")
            form.chart.data = _chart_value(manifest)
            edit_forms[manifest.id] = form

    latest = current_deployments_for([manifest.id for manifest in manifests])
    current_deployments = _manifest_current_deployments(manifests, latest)
    manifest_live_servers = {manifest_id: list(live) for manifest_id, live in current_deployments.items()}
    manifest_updates = _manifest_update_availability(manifests, manifest_live_servers)
    groups, ungrouped = _manifest_groups(manifests, manifest_live_servers, manifest_updates)
    delete_impacts = _manifest_delete_impacts(manifests, latest)

    bindings_by_manifest = {manifest.id: [] for manifest in manifests}
    for binding in (
        DeploymentManifestVersionBinding.query.filter(
            DeploymentManifestVersionBinding.manifest_id.in_(list(bindings_by_manifest))
        )
        .options(
            joinedload(DeploymentManifestVersionBinding.builder),
            joinedload(DeploymentManifestVersionBinding.pinned_image_build).joinedload(ImageBuild.batch),
        )
        .order_by(DeploymentManifestVersionBinding.placeholder_key)
        if manifests
        else []
    ):
        bindings_by_manifest[binding.manifest_id].append(binding)

    manifest_bindings = {
        str(manifest.id): [
            {
                "key": binding.placeholder_key,
                "builder_id": str(binding.builder_id),
                "pinned_image_build_id": str(binding.pinned_image_build_id) if binding.pinned_image_build_id else "",
            }
            for binding in bindings_by_manifest[manifest.id]
        ]
        for manifest in manifests
    }

    return render_template(
        "deployment_manifests/index.html",
        manifests=manifests,
        groups=groups,
        ungrouped=ungrouped,
        manifest_live_servers=manifest_live_servers,
        current_deployments=current_deployments,
        manifest_updates=manifest_updates,
        delete_impacts=delete_impacts,
        create_form=create_form,
        edit_forms=edit_forms,
        builders=Builder.query.order_by(Builder.name).all(),
        group_name_suggestions=_group_name_suggestions(),
        manifest_bindings=manifest_bindings,
        bindings_by_manifest=bindings_by_manifest,
        builder_successful_builds=_builder_successful_builds(),
        chart_options=_chart_options(),
        open_modal=open_modal,
    )


@deployment_manifests_bp.route("/")
@permission_required("deployment_manifest.view")
def index():
    return _render_index()


@deployment_manifests_bp.route("/api/placeholder-keys", methods=["POST"])
@permission_required("deployment_manifest.manage")
def placeholder_keys():
    yaml_content = request.form.get("yaml_content") or ""
    return jsonify({"keys": find_placeholder_keys(yaml_content)})


@deployment_manifests_bp.route("/api/find-images", methods=["POST"])
@permission_required("deployment_manifest.manage")
def find_images():
    """The images in the YAML that could become version placeholders."""
    try:
        slots = find_image_slots(request.form.get("yaml_content", ""))
    except yaml.YAMLError as exc:
        return jsonify({"images": [], "error": f"The YAML can't be read: {exc}"})
    public_fields = ("id", "path", "kind", "value", "key", "builder_id")
    return jsonify({"images": [{field: slot[field] for field in public_fields} for slot in slots], "error": None})


@deployment_manifests_bp.route("/api/apply-images", methods=["POST"])
@permission_required("deployment_manifest.manage")
def apply_images():
    """Turns the chosen images into placeholders. Returns the new YAML (the
    form saves it like any edit) and the bindings to add."""
    try:
        choices = json.loads(request.form.get("choices", "[]"))
        choices = [choice for choice in choices if isinstance(choice, dict)] if isinstance(choices, list) else []
        yaml_content, bindings = apply_image_slots(request.form.get("yaml_content", ""), choices)
    except (ValueError, yaml.YAMLError) as exc:
        return jsonify({"error": f"Couldn't change the YAML: {exc}"}), 400
    return jsonify({"yaml_content": yaml_content, "bindings": bindings})


@deployment_manifests_bp.route("/api/helm-default-values", methods=["POST"])
@permission_required("deployment_manifest.manage")
def helm_default_values():
    """The chart's own default values.yaml, for the form's "Load chart
    defaults" button. A blank password on an existing manifest's form falls
    back to its stored one, same as saving."""
    manifest_id = _parse_uuid(request.form.get("manifest_id"))
    if request.form.get("source") == "upload":
        return _uploaded_chart_default_values()
    if request.form.get("source") == "git":
        git_chart = HelmGitChart.query.get(_parse_uuid(request.form.get("git_chart_id")))
        if git_chart is None:
            return jsonify({"ok": False, "error": "Choose a chart first."}), 400
        try:
            return jsonify({"ok": True, "values": show_values(helm_chart_from_git(git_chart))})
        except HelmError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    chart = HelmChart(
        repo=(request.form.get("repo") or "").strip(),
        name=(request.form.get("name") or "").strip(),
        version=(request.form.get("version") or "").strip(),
        username=(request.form.get("username") or "").strip(),
        password=request.form.get("password") or "",
    )
    if not (chart.repo and chart.name and chart.version):
        return jsonify({"ok": False, "error": "Fill in the chart repository, name and version first."}), 400
    if chart.username and not chart.password and manifest_id:
        manifest = DeploymentManifest.query.get(manifest_id)
        if manifest is not None:
            chart.password = decode_credentials(manifest.encrypted_helm_repo_credentials).get("password", "")
    try:
        return jsonify({"ok": True, "values": show_values(chart)})
    except HelmError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


def _uploaded_chart_default_values():
    """Default values from a chart file picked in the form (not saved yet),
    or from one of the uploaded charts."""
    file = request.files.get("chart_file")
    if file and file.filename:
        try:
            data, info = load_chart_upload(file.read())
        except ChartArchiveError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        chart = HelmChart(repo="", name=info["name"], version=info["version"], archive=data)
    else:
        upload_id = _parse_uuid(request.form.get("upload_id"))
        upload = HelmChartUpload.query.get(upload_id) if upload_id else None
        if upload is None:
            return jsonify({"ok": False, "error": "Choose a chart file (.tgz or .zip) first."}), 400
        chart = HelmChart(repo="", name=upload.chart_name, version=upload.chart_version, archive=upload.data)
    try:
        return jsonify({"ok": True, "values": show_values(chart)})
    except HelmError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@deployment_manifests_bp.route("/create", methods=["POST"])
@permission_required("deployment_manifest.manage")
def create_manifest():
    form = DeploymentManifestForm(prefix=CREATE_PREFIX)
    form.server_ids.choices = _server_choices()
    form.allowed_user_ids.choices = _user_choices()

    if form.validate_on_submit() and not _helm_form_errors(form):
        manifest = DeploymentManifest(
            name=form.name.data,
            yaml_content=form.yaml_content.data or "",
            group_name=(form.group_name.data or "").strip() or None,
        )
        _apply_target_servers(manifest, form)
        _apply_allowed_users(manifest, form)
        _apply_helm_fields(manifest, form)
        db.session.add(manifest)
        db.session.flush()  # assign manifest.id so bindings below can reference it
        _apply_chart_upload(manifest, form)
        _apply_version_bindings(manifest, _parse_version_bindings())
        db.session.commit()

        log_activity(
            action="CREATE_DEPLOYMENT_MANIFEST",
            target_type="deployment_manifest",
            target_id=str(manifest.id),
            description=f"Created deployment manifest '{manifest.name}'",
        )

        flash(f"Manifest '{manifest.name}' created.", "success")
        return redirect(url_for("deployment_manifests.index"))

    return _render_index(create_form=form, open_modal="create-manifest-modal")


@deployment_manifests_bp.route("/<uuid:manifest_id>/edit", methods=["POST"])
@permission_required("deployment_manifest.manage")
def edit_manifest(manifest_id):
    manifest = DeploymentManifest.query.get_or_404(manifest_id)
    form = DeploymentManifestForm(prefix=_edit_prefix(manifest_id))
    form.server_ids.choices = _server_choices(include_servers=manifest.target_servers)
    form.allowed_user_ids.choices = _user_choices()

    if form.validate_on_submit() and not _helm_form_errors(form, manifest):
        manifest.name = form.name.data
        manifest.yaml_content = form.yaml_content.data or ""
        manifest.group_name = (form.group_name.data or "").strip() or None
        _apply_target_servers(manifest, form)
        _apply_allowed_users(manifest, form)
        _apply_helm_fields(manifest, form)
        _apply_chart_upload(manifest, form)
        _apply_version_bindings(manifest, _parse_version_bindings())
        db.session.commit()

        log_activity(
            action="UPDATE_DEPLOYMENT_MANIFEST",
            target_type="deployment_manifest",
            target_id=str(manifest.id),
            description=f"Updated deployment manifest '{manifest.name}'",
        )

        flash(f"Manifest '{manifest.name}' updated.", "success")
        return redirect(url_for("deployment_manifests.index"))

    return _render_index(open_modal=f"edit-manifest-modal-{manifest_id}", invalid_edit=(manifest_id, form))


@deployment_manifests_bp.route("/reorder", methods=["POST"])
@permission_required("deployment_manifest.manage")
def reorder_manifests():
    """Persists a group's drag-and-drop order — one flat list per group_name
    (unlike menus' top-level/children split, manifest groups aren't nested).
    A group deploy walks manifest.order ascending; a group stop walks it
    descending (see deploy()/stop() below and _manifest_groups above).
    """
    payload = request.get_json(silent=True) or {}
    group_name = (payload.get("group_name") or "").strip() or None
    manifest_ids = payload.get("manifest_ids", [])

    if not isinstance(manifest_ids, list):
        return jsonify({"error": "Invalid payload."}), 400

    try:
        ids = [uuid.UUID(mid) for mid in manifest_ids]
    except (ValueError, AttributeError, TypeError):
        return jsonify({"error": "Invalid manifest id."}), 400

    manifests = {m.id: m for m in DeploymentManifest.query.filter(DeploymentManifest.id.in_(ids)).all()}
    if len(manifests) != len(ids):
        return jsonify({"error": "One or more manifests no longer exist."}), 400

    if any(manifests[mid].group_name != group_name for mid in ids):
        return jsonify({"error": "All manifests being reordered must belong to the same group."}), 400

    for index, manifest_id in enumerate(ids):
        manifests[manifest_id].order = index

    db.session.commit()

    log_activity(
        action="REORDER_DEPLOYMENT_MANIFESTS",
        target_type="deployment_manifest",
        description=f"Reordered manifests in group '{group_name or '(ungrouped)'}'",
    )

    return jsonify({"status": "ok"})


@deployment_manifests_bp.route("/<uuid:manifest_id>/delete", methods=["POST"])
@permission_required("deployment_manifest.manage")
def delete_manifest(manifest_id):
    manifest = DeploymentManifest.query.get_or_404(manifest_id)
    name = manifest.name

    fail_queued_executions(
        DeploymentExecution.manifest_id == manifest.id, f"Manifest '{name}' was deleted before this deployment ran."
    )
    # Version bindings mean nothing without the manifest; uploaded charts are
    # shared, so they stay; workflow steps just drop it; deploy history keeps
    # its name.
    DeploymentManifestVersionBinding.query.filter_by(manifest_id=manifest.id).delete()
    db.session.execute(
        workflow_step_manifests.delete().where(workflow_step_manifests.c.manifest_id == manifest.id)
    )
    DeploymentExecution.query.filter_by(manifest_id=manifest.id).update(
        {"manifest_id": None, "manifest_name": name}, synchronize_session=False
    )
    # Pod checks keep their saved name; a queued one reports it deleted.
    PodCheckResult.query.filter_by(manifest_id=manifest.id).update({"manifest_id": None}, synchronize_session=False)

    manifest_id_str = str(manifest.id)
    db.session.delete(manifest)
    db.session.commit()

    log_activity(
        action="DELETE_DEPLOYMENT_MANIFEST",
        target_type="deployment_manifest",
        target_id=manifest_id_str,
        description=f"Deleted deployment manifest '{name}'",
    )

    flash(f"Manifest '{name}' deleted.", "success")
    return redirect(url_for("deployment_manifests.index"))


@deployment_manifests_bp.route("/archived")
@permission_required("deployment_manifest.manage")
def archived():
    manifests = DeploymentManifest.query.filter_by(is_active=False).order_by(DeploymentManifest.name).all()
    # No live-status/update computation needed here — the archived page has
    # no Deploy/Stop/Update buttons, just a Restore action, so the empty
    # dicts below are enough for _manifest_groups' grouping-only use.
    groups, ungrouped = _manifest_groups(manifests, {}, {})
    return render_template("deployment_manifests/archived.html", groups=groups, ungrouped=ungrouped)


@deployment_manifests_bp.route("/<uuid:manifest_id>/archive", methods=["POST"])
@permission_required("deployment_manifest.manage")
def archive_manifest(manifest_id):
    manifest = DeploymentManifest.query.get_or_404(manifest_id)
    manifest.is_active = False
    db.session.commit()

    log_activity(
        action="ARCHIVE_DEPLOYMENT_MANIFEST",
        target_type="deployment_manifest",
        target_id=str(manifest.id),
        description=f"Archived deployment manifest '{manifest.name}'",
    )

    flash(f"'{manifest.name}' archived.", "info")
    return redirect(url_for("deployment_manifests.index"))


@deployment_manifests_bp.route("/<uuid:manifest_id>/restore", methods=["POST"])
@permission_required("deployment_manifest.manage")
def restore_manifest(manifest_id):
    manifest = DeploymentManifest.query.get_or_404(manifest_id)
    manifest.is_active = True
    db.session.commit()

    log_activity(
        action="RESTORE_DEPLOYMENT_MANIFEST",
        target_type="deployment_manifest",
        target_id=str(manifest.id),
        description=f"Restored deployment manifest '{manifest.name}'",
    )

    flash(f"'{manifest.name}' restored.", "success")
    return redirect(url_for("deployment_manifests.archived"))


def _load_manifests_from_form():
    manifest_ids = [_parse_uuid(raw) for raw in request.form.getlist("manifest_ids")]
    return [m for m in (DeploymentManifest.query.get(mid) for mid in manifest_ids if mid) if m is not None]


def _ordered_by_group(manifests, reverse):
    """A group deploy/update walks manifest.order ascending; a group
    stop/restart walks it descending (tear down/restart in reverse of how
    things went up) — don't just trust whatever order the client submitted
    manifest_ids in. Standalone (mixed-group or ungrouped) selections are
    left as submitted.
    """
    group_names = {manifest.group_name for manifest in manifests}
    group_name = group_names.pop() if len(group_names) == 1 else None
    if group_name is not None:
        manifests.sort(key=lambda m: (m.order, m.name), reverse=reverse)
    return manifests, group_name


@deployment_manifests_bp.route("/api/preview", methods=["POST"])
@permission_required("deployment_manifest.view")
def preview():
    """Resolved-version + target-server preview for the Deploy/Update
    trigger confirmation modals — never applies anything, just resolves.
    """
    manifests = _load_manifests_from_form()

    previews = []
    for manifest in manifests:
        entry = {
            "manifest_id": str(manifest.id),
            "name": manifest.name,
            "servers": [server.name for server in manifest.target_servers],
        }
        try:
            _rendered, resolved_versions = resolve_manifest(manifest)
            entry["resolved_versions"] = resolved_versions
            entry["error"] = None
        except UnresolvedPlaceholderError as exc:
            entry["resolved_versions"] = {}
            entry["error"] = str(exc)
        previews.append(entry)

    return jsonify({"previews": previews})


def back_url(default):
    """Where a deploy or restart returns to: the map when it was asked for there."""
    return url_for("deployment_map.index") if request.values.get("from") == "map" else default


def trigger_deploy(manifests, activity_action, verb, no_manifest_message, back=None):
    """Shared body for deploy() and update() — an update IS a deploy, just
    surfaced under a different button/permission for the case where a
    manifest is already live everywhere and a newer version showed up
    since (see worker.get_available_update). Both re-resolve fresh, so
    there's no behavioral difference at the enqueue level. `back`: where to
    go afterwards, if not the Manifests page (Releases uses this too).
    """
    back = back_url(back or url_for("deployment_manifests.index"))
    if not manifests:
        flash(no_manifest_message, "error")
        return redirect(back)

    # Deploying/updating an archived manifest is refused — but restart()/
    # stop() (the *teardown*-style actions, _trigger_teardown_style_action)
    # deliberately don't share this check: an archived manifest that's
    # still deployed must still be stoppable/restartable, only *new*
    # rollouts of it are blocked.
    disabled = [manifest.name for manifest in manifests if not manifest.is_active]
    if disabled:
        flash(f"Cannot {verb}: archived manifest(s): {', '.join(disabled)}.", "error")
        return redirect(back)

    servers = {server for manifest in manifests for server in manifest.target_servers}
    if not servers:
        flash("None of the selected Manifests have any target servers configured.", "error")
        return redirect(back)

    enforce_trigger_access(manifests)

    manifests, group_name = _ordered_by_group(manifests, reverse=False)

    run, execution_count = enqueue_deployment_run(
        manifests=manifests, triggered_by=current_user.id, group_name=group_name
    )

    log_activity(
        action=activity_action,
        target_type="deployment_run",
        target_id=str(run.id),
        description=f"Triggered a {verb} run ({len(manifests)} manifest(s), {execution_count} execution(s))",
    )

    runs_url = url_for("deployment_runs.index")
    flash(
        Markup(
            f"{verb.capitalize()} queued ({execution_count} execution(s)). "
            f'<a href="{runs_url}" class="link link-primary">View in Deployment Runs</a>'
        ),
        "success",
    )
    return redirect(back)


@deployment_manifests_bp.route("/deploy", methods=["POST"])
@permission_required("deployment.deploy")
def deploy():
    return trigger_deploy(
        _load_manifests_from_form(), "TRIGGER_DEPLOYMENT_RUN", "deployment", "Select at least one Manifest to deploy."
    )


@deployment_manifests_bp.route("/update", methods=["POST"])
@permission_required("deployment.update")
def update():
    return trigger_deploy(
        _load_manifests_from_form(), "TRIGGER_DEPLOYMENT_UPDATE", "update", "Select at least one Manifest to update."
    )


def _teardown_style_preview(manifests, reverse):
    """Shared body for stop_preview()/restart_preview() — which (manifest,
    server) pairs are actually currently deployed, in the order the actual
    action will use. Never acts, just reports.
    """
    manifests, _group_name = _ordered_by_group(manifests, reverse=reverse)

    previews = []
    for manifest in manifests:
        live_servers = [
            server.name for server in manifest.target_servers if is_currently_deployed(manifest.id, server.id)
        ]
        previews.append({"manifest_id": str(manifest.id), "name": manifest.name, "servers": live_servers})

    return jsonify({"previews": previews})


def _trigger_teardown_style_action(
    manifests, action, activity_action, verb, no_manifest_message, nothing_message
):
    """Shared body for stop()/restart() — both only ever act on (manifest,
    server) pairs that are actually currently deployed (see
    enqueue_deployment_run's stop/restart branch), walking a shared group
    in DESCENDING order (reverse of how a group deploy/update goes up).
    """
    if not manifests:
        flash(no_manifest_message, "error")
        return redirect(back_url(url_for("deployment_manifests.index")))

    enforce_trigger_access(manifests)

    manifests, group_name = _ordered_by_group(manifests, reverse=True)

    run, execution_count = enqueue_deployment_run(
        manifests=manifests, triggered_by=current_user.id, group_name=group_name, action=action
    )

    if execution_count == 0:
        db.session.delete(run)
        db.session.commit()
        flash(nothing_message, "info")
        return redirect(back_url(url_for("deployment_manifests.index")))

    log_activity(
        action=activity_action,
        target_type="deployment_run",
        target_id=str(run.id),
        description=f"Triggered a {verb} run ({len(manifests)} manifest(s), {execution_count} execution(s))",
    )

    runs_url = url_for("deployment_runs.index")
    flash(
        Markup(
            f"{verb.capitalize()} queued ({execution_count} execution(s)). "
            f'<a href="{runs_url}" class="link link-primary">View in Deployment Runs</a>'
        ),
        "success",
    )
    return redirect(back_url(url_for("deployment_manifests.index")))


@deployment_manifests_bp.route("/api/stop-preview", methods=["POST"])
@permission_required("deployment_manifest.view")
def stop_preview():
    return _teardown_style_preview(_load_manifests_from_form(), reverse=True)


@deployment_manifests_bp.route("/stop", methods=["POST"])
@permission_required("deployment.stop")
def stop():
    return _trigger_teardown_style_action(
        _load_manifests_from_form(),
        action="stop",
        activity_action="TRIGGER_DEPLOYMENT_STOP",
        verb="stop",
        no_manifest_message="Select at least one Manifest to stop.",
        nothing_message="Nothing currently deployed for the selected manifest(s).",
    )


@deployment_manifests_bp.route("/api/restart-preview", methods=["POST"])
@permission_required("deployment_manifest.view")
def restart_preview():
    return _teardown_style_preview(_load_manifests_from_form(), reverse=True)


@deployment_manifests_bp.route("/restart", methods=["POST"])
@permission_required("deployment.restart")
def restart():
    return _trigger_teardown_style_action(
        _load_manifests_from_form(),
        action="restart",
        activity_action="TRIGGER_DEPLOYMENT_RESTART",
        verb="restart",
        no_manifest_message="Select at least one Manifest to restart.",
        nothing_message="Nothing currently deployed for the selected manifest(s) to restart.",
    )


@deployment_manifests_bp.route("/api/detect-preview", methods=["POST"])
@permission_required("deployment.deploy")
def detect_preview():
    """Read-only: for each selected manifest and each of its target servers,
    whether the app is already running there and on which versions."""
    manifests = _load_manifests_from_form()
    enforce_trigger_access(manifests)
    results = [
        {
            "manifest_id": str(manifest.id),
            "name": manifest.name,
            "servers": [public_detect_result(detect_on_server(manifest, server)) for server in manifest.target_servers],
        }
        for manifest in manifests
    ]
    return jsonify({"results": results})


@deployment_manifests_bp.route("/pod-checks", methods=["POST"])
@permission_required("deployment.check")
def start_pod_check():
    """Queues a read-only check that each selected manifest's pods are
    running on its servers; the page polls pod_check_status for the result."""
    manifests = _load_manifests_from_form()
    if not manifests:
        return jsonify({"ok": False, "error": "Pick at least one manifest."}), 400
    wait_seconds = request.form.get("wait_seconds", "0")
    allowed = {str(seconds): seconds for seconds, _label in POD_CHECK_WAIT_CHOICES}
    if wait_seconds not in allowed:
        return jsonify({"ok": False, "error": "Pick how long to wait from the list."}), 400
    enforce_trigger_access(manifests)
    check = enqueue_pod_check(manifests, current_user.id, wait_seconds=allowed[wait_seconds])
    log_activity(
        action="CHECK_PODS",
        target_type="pod_check",
        target_id=str(check.id),
        description=f"Checked pods of: {', '.join(manifest.name for manifest in manifests)}",
    )
    return jsonify({"ok": True, "status_url": url_for("deployment_manifests.pod_check_status", check_id=check.id)})


def _cluster_pods_url(result):
    """Link to the server's cluster Pods page, in the namespace the checked
    workloads run in, when this user can open it (else None). A Helm
    release with nothing read back yet falls back to the manifest's
    namespace; YAML with no namespace, or several, opens all namespaces."""
    server = result.server
    if (
        server is None
        or server.connection_type != KUBE_CONNECTION_TYPE
        or not current_user.has_permission("deployment_pod.view")
        or not server.is_accessible_to(current_user)
    ):
        return None
    namespaces = {workload.get("namespace") for workload in result.workloads or []}
    namespace = namespaces.pop() if len(namespaces) == 1 else None
    if namespace is None and not result.workloads and result.manifest is not None and result.manifest.is_helm:
        namespace = result.manifest.helm_namespace
    if namespace:
        return url_for("deployment_pods.list_pods", server_id=server.id, namespace=namespace)
    return url_for("deployment_pods.list_pods", server_id=server.id)


@deployment_manifests_bp.route("/pod-checks/<uuid:check_id>")
@permission_required("deployment.check")
def pod_check_status(check_id):
    check = PodCheck.query.get_or_404(check_id)
    return jsonify(
        {
            "status": check.status,
            "error": check.error,
            "results": [dict(result.public(), pods_url=_cluster_pods_url(result)) for result in check.results],
        }
    )


@deployment_manifests_bp.route("/detect", methods=["POST"])
@permission_required("deployment.deploy")
def detect():
    """Marks the ticked (manifest, server) pairs as deployed, after checking
    each again. Changes nothing on the servers."""
    pairs = []
    for raw in request.form.getlist("pairs"):
        manifest_id, _sep, server_id = raw.partition(":")
        manifest = DeploymentManifest.query.get(_parse_uuid(manifest_id)) if _parse_uuid(manifest_id) else None
        server_uuid = _parse_uuid(server_id)
        server = next((s for s in manifest.target_servers if s.id == server_uuid), None) if manifest else None
        if manifest is None or server is None:
            abort(400)
        pairs.append((manifest, server))
    if not pairs:
        flash("Tick at least one server to mark as deployed.", "error")
        return redirect(url_for("deployment_manifests.index"))
    enforce_trigger_access(list({manifest for manifest, _server in pairs}))

    run, marked, skipped = mark_detected(pairs, current_user)
    if run is not None:
        names = ", ".join(f"{manifest.name} on {server.name}" for manifest, server, _result in marked)
        log_activity(
            action="DETECT_DEPLOYMENT",
            target_type="deployment_run",
            target_id=str(run.id),
            description=f"Marked as deployed after detecting it running: {names}",
        )
        flash(f"Marked as deployed: {names}.", "success")
    if skipped:
        reasons = {
            "missing": "not found", "partial": "only partly found", "already": "already deployed",
            "unhealthy": "release isn't deployed", "unsupported": "can't be checked", "error": "couldn't be checked",
        }
        names = ", ".join(
            f"{manifest.name} on {server.name} ({reasons.get(result['state'], result['state'])})"
            for manifest, server, result in skipped
        )
        flash(f"Not marked: {names}.", "error")
    return redirect(url_for("deployment_manifests.index"))
