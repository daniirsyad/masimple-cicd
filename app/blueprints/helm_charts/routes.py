"""Uploaded Helm charts, shared by every manifest whose chart source is
"upload". Gated by the manifest permissions: charts are part of manifests."""
import io

from flask import flash, redirect, render_template, send_file, url_for

from app.blueprints.helm_charts import helm_charts_bp
from app.blueprints.helm_charts.forms import HelmChartUploadForm
from app.extensions import db
from app.models import DeploymentExecution, DeploymentManifest, HelmChartUpload
from app.services.deployment.helm import (
    ChartArchiveError,
    add_chart_upload,
    load_chart_upload,
    read_chart_values,
    values_from_templates,
)
from app.services.deployment.worker import fail_queued_executions
from app.utils.decorators import permission_required
from app.utils.logger import log_activity


def _render_index(form=None):
    charts = HelmChartUpload.query.order_by(HelmChartUpload.chart_name, HelmChartUpload.uploaded_at.desc()).all()
    used_by = {chart.id: [] for chart in charts}
    for chart_id, name in (
        db.session.query(DeploymentManifest.helm_chart_upload_id, DeploymentManifest.name)
        .filter(DeploymentManifest.helm_chart_upload_id.isnot(None))
        .order_by(DeploymentManifest.name)
    ):
        used_by[chart_id].append(name)
    delete_impacts = {
        chart_id: f"Used by {len(names)} manifest(s), which will need a new chart before they can deploy. "
        "Whatever they already deployed keeps running."
        for chart_id, names in used_by.items()
        if names
    }
    return render_template(
        "helm_charts/index.html",
        charts=charts,
        used_by=used_by,
        delete_impacts=delete_impacts,
        form=form or HelmChartUploadForm(),
        open_modal="upload-chart-modal" if form is not None else None,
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
