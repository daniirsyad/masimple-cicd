"""Helm charts shared by every Helm manifest: uploaded archives (chart
source "upload") and chart folders in a registered Git repository (chart
source "git"). Gated by the manifest permissions: charts are part of
manifests."""
import io
import uuid

from flask import flash, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy.orm import joinedload

from app.blueprints.helm_charts import helm_charts_bp
from app.blueprints.helm_charts.forms import HelmChartUploadForm, HelmGitChartForm
from app.extensions import db
from app.models import DeploymentExecution, DeploymentManifest, HelmChartUpload, HelmGitChart, Repository
from app.services.deployment.helm import (
    ChartArchiveError,
    HelmError,
    add_chart_upload,
    load_chart_upload,
    read_chart_values,
    values_from_templates,
)
from app.services.deployment.helm_git import inspect_git_chart
from app.services.deployment.worker import fail_queued_executions
from app.utils.decorators import permission_required
from app.utils.logger import log_activity
from app.utils.timezone import time_ago

USED_BY_IMPACT = (
    "Used by {count} manifest(s), which will need a new chart before they can deploy. "
    "Whatever they already deployed keeps running."
)


def _used_by(column, ids):
    """{chart_id: [manifest names]} for one chart link column."""
    used_by = {chart_id: [] for chart_id in ids}
    for chart_id, name in (
        db.session.query(column, DeploymentManifest.name).filter(column.isnot(None)).order_by(DeploymentManifest.name)
    ):
        used_by.setdefault(chart_id, []).append(name)
    return used_by


def _repository_choices():
    return [("", "Choose a repository")] + [
        (str(repo.id), repo.full_name) for repo in Repository.query.order_by(Repository.full_name)
    ]


def _git_edit_prefix(chart_id):
    return f"git-chart-{chart_id}-"


def _render_index(form=None, git_form=None, open_modal=None, invalid_git=None):
    charts = HelmChartUpload.query.order_by(HelmChartUpload.chart_name, HelmChartUpload.uploaded_at.desc()).all()
    git_charts = (
        HelmGitChart.query.options(joinedload(HelmGitChart.repository)).order_by(HelmGitChart.chart_name).all()
    )
    used_by = _used_by(DeploymentManifest.helm_chart_upload_id, [chart.id for chart in charts])
    git_used_by = _used_by(DeploymentManifest.helm_git_chart_id, [chart.id for chart in git_charts])
    delete_impacts = {
        chart_id: USED_BY_IMPACT.format(count=len(names))
        for chart_id, names in {**used_by, **git_used_by}.items()
        if names
    }

    repository_choices = _repository_choices()
    git_form = git_form or HelmGitChartForm(prefix="git-chart-new-")
    git_form.repository_id.choices = repository_choices
    invalid_id, invalid_form = invalid_git or (None, None)
    git_edit_forms = {}
    for chart in git_charts:
        if chart.id == invalid_id:
            edit_form = invalid_form
        else:
            edit_form = HelmGitChartForm(obj=chart, prefix=_git_edit_prefix(chart.id))
            edit_form.repository_id.data = str(chart.repository_id or "")
        edit_form.repository_id.choices = repository_choices
        git_edit_forms[chart.id] = edit_form

    return render_template(
        "helm_charts/index.html",
        charts=charts,
        git_charts=git_charts,
        used_by=used_by,
        git_used_by=git_used_by,
        delete_impacts=delete_impacts,
        form=form or HelmChartUploadForm(),
        git_form=git_form,
        git_edit_forms=git_edit_forms,
        has_repositories=len(repository_choices) > 1,
        open_modal=open_modal or ("upload-chart-modal" if form is not None else None),
    )


@helm_charts_bp.route("/")
@permission_required("deployment_manifest.view")
def index():
    return _render_index()


@helm_charts_bp.route("/upload", methods=["POST"])
@permission_required("deployment_manifest.manage")
def upload():
    form = HelmChartUploadForm()
    if form.validate_on_submit():
        file = form.chart_file.data
        try:
            data, info = load_chart_upload(file.read())
            existing = HelmChartUpload.query.filter_by(sha256=info["sha256"]).first()
            chart = add_chart_upload(data, info, file.filename)
        except ChartArchiveError as exc:
            form.chart_file.errors = [*form.chart_file.errors, str(exc)]
            return _render_index(form)
        if existing is not None:
            flash(f"{chart.label} is already uploaded (as {chart.filename}).", "info")
            return redirect(url_for("helm_charts.index"))
        db.session.commit()
        log_activity(
            action="UPLOAD_HELM_CHART",
            target_type="helm_chart",
            target_id=str(chart.id),
            description=f"Uploaded Helm chart {chart.label} ({chart.filename})",
        )
        flash(f"{chart.label} uploaded.", "success")
        return redirect(url_for("helm_charts.index"))
    return _render_index(form)


@helm_charts_bp.route("/<uuid:chart_id>/download")
@permission_required("deployment_manifest.view")
def download(chart_id):
    chart = HelmChartUpload.query.get_or_404(chart_id)
    return send_file(
        io.BytesIO(chart.data), mimetype="application/gzip", as_attachment=True,
        download_name=f"{chart.chart_name}-{chart.chart_version}.tgz",
    )


@helm_charts_bp.route("/<uuid:chart_id>/values")
@permission_required("deployment_manifest.view")
def values(chart_id):
    """The chart's default values, loaded into its View values dialog when
    first opened (the page itself never reads the archives)."""
    chart = HelmChartUpload.query.get_or_404(chart_id)
    text, error, from_templates = None, None, False
    try:
        text = read_chart_values(chart.data)
        if not text.strip():
            text, from_templates = values_from_templates(chart.data), True
    except ChartArchiveError as exc:
        error = str(exc)
    return render_template("helm_charts/_values.html", text=text, error=error, from_templates=from_templates)


@helm_charts_bp.route("/<uuid:chart_id>/delete", methods=["POST"])
@permission_required("deployment_manifest.manage")
def delete(chart_id):
    chart = HelmChartUpload.query.get_or_404(chart_id)
    label = chart.label

    # Manifests using it are unlinked (Needs a new chart), never deleted;
    # their queued deploys can't run without it.
    manifest_ids = [row.id for row in DeploymentManifest.query.with_entities(DeploymentManifest.id).filter_by(
        helm_chart_upload_id=chart.id
    )]
    if manifest_ids:
        fail_queued_executions(
            DeploymentExecution.manifest_id.in_(manifest_ids), f"Helm chart {label} was deleted before this deployment ran."
        )
        DeploymentManifest.query.filter(DeploymentManifest.id.in_(manifest_ids)).update(
            {"helm_chart_upload_id": None}, synchronize_session=False
        )
    chart_id_str = str(chart.id)
    db.session.delete(chart)
    db.session.commit()

    log_activity(
        action="DELETE_HELM_CHART",
        target_type="helm_chart",
        target_id=chart_id_str,
        description=f"Deleted Helm chart {label}"
        + (f" ({len(manifest_ids)} manifest(s) unlinked)" if manifest_ids else ""),
    )
    flash(
        f"{label} deleted." + (f" {len(manifest_ids)} manifest(s) need a new chart." if manifest_ids else ""), "success"
    )
    return redirect(url_for("helm_charts.index"))


def _parse_uuid(value):
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError):
        return None


def _found_json(found):
    chart = found["chart"]
    if chart is not None:
        chart = {key: chart[key] for key in ("name", "version", "path", "commit", "subject")} | {
            "when": time_ago(chart["committed_at"])
        }
    return {"ok": True, "refs": found["refs"], "charts": found["charts"], "chart": chart, "error": found["error"]}


@helm_charts_bp.route("/git/inspect")
@permission_required("deployment_manifest.manage")
def inspect_git():
    """What a repository + branch/tag + folder holds (or a saved Git chart's,
    with chart_id), for the forms' suggestions and their status line.
    Fetches the repository, so the forms call it on change, not per key."""
    chart_id = _parse_uuid(request.args.get("chart_id"))
    if chart_id is not None:
        git_chart = HelmGitChart.query.get_or_404(chart_id)
        if git_chart.repository is None:
            return jsonify({"ok": False, "error": f"{git_chart.repository_name} was removed from Git Sources."})
        repository, ref, path = git_chart.repository, git_chart.git_ref, git_chart.chart_path
    else:
        repository = Repository.query.get(_parse_uuid(request.args.get("repository_id")))
        if repository is None:
            return jsonify({"ok": False, "error": "Choose a repository."})
        ref, path = request.args.get("ref", ""), request.args.get("path", "")
    try:
        return jsonify(_found_json(inspect_git_chart(repository, ref, path)))
    except HelmError as exc:
        return jsonify({"ok": False, "error": str(exc)})


def _save_git_chart(form, git_chart):
    """Checks the folder really holds a chart, then fills `git_chart` from
    the form. Returns False (with the error on the form) if it doesn't."""
    repository = Repository.query.get(_parse_uuid(form.repository_id.data))
    if repository is None:
        form.repository_id.errors = [*form.repository_id.errors, "Choose a repository."]
        return False
    try:
        found = inspect_git_chart(repository, form.git_ref.data, form.chart_path.data)
    except HelmError as exc:
        form.repository_id.errors = [*form.repository_id.errors, str(exc)]
        return False
    if found["chart"] is None:
        field = form.git_ref if found["error"].startswith(("No branch", "Enter a branch")) else form.chart_path
        field.errors = [*field.errors, found["error"]]
        return False
    git_chart.repository = repository
    git_chart.repository_name = repository.full_name
    git_chart.git_ref = form.git_ref.data.strip()
    git_chart.chart_path = found["chart"]["path"]
    git_chart.chart_name = found["chart"]["name"]
    return True


@helm_charts_bp.route("/git/add", methods=["POST"])
@permission_required("deployment_manifest.manage")
def add_git():
    form = HelmGitChartForm(prefix="git-chart-new-")
    form.repository_id.choices = _repository_choices()
    git_chart = HelmGitChart()
    if not (form.validate_on_submit() and _save_git_chart(form, git_chart)):
        return _render_index(git_form=form, open_modal="add-git-chart-modal")
    db.session.add(git_chart)
    db.session.commit()
    log_activity(
        action="ADD_HELM_GIT_CHART",
        target_type="helm_chart",
        target_id=str(git_chart.id),
        description=f"Added Helm chart {git_chart.chart_name} from {git_chart.repository_name} {git_chart.where}",
    )
    flash(f"{git_chart.chart_name} added.", "success")
    return redirect(url_for("helm_charts.index"))


@helm_charts_bp.route("/git/<uuid:chart_id>/edit", methods=["POST"])
@permission_required("deployment_manifest.manage")
def edit_git(chart_id):
    git_chart = HelmGitChart.query.get_or_404(chart_id)
    form = HelmGitChartForm(prefix=_git_edit_prefix(chart_id))
    form.repository_id.choices = _repository_choices()
    if not (form.validate_on_submit() and _save_git_chart(form, git_chart)):
        db.session.rollback()
        return _render_index(open_modal=f"edit-git-chart-modal-{chart_id}", invalid_git=(chart_id, form))
    # Manifests show the chart's name; keep it in step with Chart.yaml.
    DeploymentManifest.query.filter_by(helm_git_chart_id=git_chart.id).update(
        {"helm_chart_name": git_chart.chart_name}, synchronize_session=False
    )
    db.session.commit()
    log_activity(
        action="UPDATE_HELM_GIT_CHART",
        target_type="helm_chart",
        target_id=str(git_chart.id),
        description=f"Updated Helm chart {git_chart.chart_name}: {git_chart.repository_name} {git_chart.where}",
    )
    flash(f"{git_chart.chart_name} saved.", "success")
    return redirect(url_for("helm_charts.index"))


@helm_charts_bp.route("/git/<uuid:chart_id>/values")
@permission_required("deployment_manifest.view")
def git_values(chart_id):
    """A Git chart's default values, read from its folder when the View
    values dialog first opens."""
    git_chart = HelmGitChart.query.get_or_404(chart_id)
    text, error, from_templates = None, None, False
    try:
        if git_chart.repository is None:
            raise HelmError(f"{git_chart.repository_name} was removed from Git Sources.")
        found = inspect_git_chart(git_chart.repository, git_chart.git_ref, git_chart.chart_path, with_archive=True)
        if found["chart"] is None:
            raise HelmError(found["error"])
        data = found["chart"]["archive"]
        text = read_chart_values(data)
        if not text.strip():
            text, from_templates = values_from_templates(data), True
    except (HelmError, ChartArchiveError) as exc:
        error = str(exc)
    return render_template("helm_charts/_values.html", text=text, error=error, from_templates=from_templates)


@helm_charts_bp.route("/git/<uuid:chart_id>/delete", methods=["POST"])
@permission_required("deployment_manifest.manage")
def delete_git(chart_id):
    git_chart = HelmGitChart.query.get_or_404(chart_id)
    name = git_chart.chart_name
    manifest_ids = [row.id for row in DeploymentManifest.query.with_entities(DeploymentManifest.id).filter_by(
        helm_git_chart_id=git_chart.id
    )]
    if manifest_ids:
        fail_queued_executions(
            DeploymentExecution.manifest_id.in_(manifest_ids), f"Helm chart {name} was deleted before this deployment ran."
        )
        DeploymentManifest.query.filter(DeploymentManifest.id.in_(manifest_ids)).update(
            {"helm_git_chart_id": None}, synchronize_session=False
        )
    chart_id_str = str(git_chart.id)
    db.session.delete(git_chart)
    db.session.commit()
    log_activity(
        action="DELETE_HELM_GIT_CHART",
        target_type="helm_chart",
        target_id=chart_id_str,
        description=f"Deleted Helm chart {name} (from Git)"
        + (f" ({len(manifest_ids)} manifest(s) unlinked)" if manifest_ids else ""),
    )
    flash(f"{name} deleted." + (f" {len(manifest_ids)} manifest(s) need a new chart." if manifest_ids else ""), "success")
    return redirect(url_for("helm_charts.index"))
