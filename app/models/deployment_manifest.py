import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import UUID

from app.extensions import db

deployment_manifest_servers = db.Table(
    "deployment_manifest_servers",
    db.Column("manifest_id", UUID(as_uuid=True), db.ForeignKey("deployment_manifests.id"), primary_key=True),
    db.Column("server_id", UUID(as_uuid=True), db.ForeignKey("deployment_servers.id"), primary_key=True),
)

deployment_manifest_users = db.Table(
    "deployment_manifest_users",
    db.Column("manifest_id", UUID(as_uuid=True), db.ForeignKey("deployment_manifests.id"), primary_key=True),
    db.Column("user_id", UUID(as_uuid=True), db.ForeignKey("users.id"), primary_key=True),
)


class DeploymentManifest(db.Model):
    __tablename__ = "deployment_manifests"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.String, nullable=False)
    yaml_content = db.Column(db.Text, nullable=False)
    # Purely organizational — powers the /deployment-manifests page's "Deploy
    # Group" button grouping, same role as Builder.group_name. A manifest
    # with no group_name is standalone; one with a group_name deploys
    # together with every other manifest sharing that name.
    group_name = db.Column(db.String, nullable=True)
    # Position within its group_name, user-configurable via drag-and-drop
    # (see deployment_manifests.reorder_manifests). Deploying a group walks
    # manifests in ascending order; stopping a group walks them in
    # descending order (tear down in reverse of how they went up).
    order = db.Column(db.Integer, default=0, nullable=False)
    status = db.Column(db.String, default="active", nullable=False)
    # Disabled (archived) manifests drop off the main list onto a separate
    # Archived page, and stop being deployable/selectable for new build-
    # step authoring — see deployment_manifests.routes.archive/restore, its
    # deploy()/update()/restart() guards (never stop() — an archived
    # manifest that's still deployed must still be stoppable), and
    # app/services/workflow/resolver.py's resolve_step_manifests(), which
    # drops a disabled manifest from group resolution on every future
    # workflow run, not just new step authoring.
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    # "yaml": yaml_content is applied with kubectl. "helm": the manifest is a
    # Helm release (`helm upgrade --install`) and yaml_content is its values
    # file, so {{SYS:VERSION}} placeholders and version bindings work the
    # same way. Helm manifests only target "kube" servers.
    source_type = db.Column(db.String, default="yaml", server_default="yaml", nullable=False)
    # Chart repository: an https:// chart repo or an oci:// registry path
    # (the chart name is appended for OCI). Version is required, so a deploy
    # never silently picks up a new chart release.
    # "repo" (helm_chart_repo below), "upload" (the shared HelmChartUpload
    # in helm_chart_upload_id; helm_chart_name/helm_chart_version then mirror the upload
    # being deployed, so the version string and list badge work the same) or
    # "git" (the shared HelmGitChart in helm_git_chart_id; helm_chart_name
    # mirrors it, and the version is whatever Chart.yaml says at deploy time).
    helm_chart_source = db.Column(db.String, default="repo", server_default="repo", nullable=False)
    helm_chart_repo = db.Column(db.String, nullable=True)
    helm_chart_name = db.Column(db.String, nullable=True)
    helm_chart_version = db.Column(db.String, nullable=True)
    # Upload source: the chart it deploys. Emptied when that chart is
    # deleted; the manifest then needs a new one (needs_chart) to deploy.
    helm_chart_upload_id = db.Column(UUID(as_uuid=True), db.ForeignKey("helm_chart_uploads.id"), nullable=True, index=True)
    helm_chart_upload = db.relationship("HelmChartUpload", backref=db.backref("manifests", lazy="dynamic"))
    # Git source: the chart folder it deploys. Emptied when that chart is
    # deleted, like helm_chart_upload_id.
    helm_git_chart_id = db.Column(UUID(as_uuid=True), db.ForeignKey("helm_git_charts.id"), nullable=True, index=True)
    helm_git_chart = db.relationship("HelmGitChart", backref=db.backref("manifests", lazy="dynamic"))
    helm_release_name = db.Column(db.String, nullable=True)
    helm_namespace = db.Column(db.String, nullable=True)
    # Optional {"username", "password"} JSON for a private repo/registry,
    # Fernet-encrypted like DeploymentServer.encrypted_credentials.
    encrypted_helm_repo_credentials = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    target_servers = db.relationship(
        "DeploymentServer", secondary=deployment_manifest_servers, backref=db.backref("manifests", lazy="dynamic")
    )
    # Users allowed to deploy/update/stop/restart this specific manifest,
    # in addition to whoever holds deployment_manifest.manage (which always
    # grants full access). Deliberately per-USER, not per-role (unlike
    # DeploymentServer.allowed_roles) — per explicit request.
    #
    # Semantics differ from DeploymentServer.allowed_roles on purpose: an
    # EMPTY list there means "locked to deployment_server.manage users
    # only"; here it means "unrestricted — anyone holding the relevant
    # deployment.* permission may act on it". Matching DeploymentServer's
    # locked-by-default behavior would have silently locked every
    # already-existing manifest out from under whoever was using it the
    # moment this shipped, which no server-provisioning workflow was ever
    # asking for. Restriction here is opt-in: only once a manifest actually
    # has allowed_users assigned does the check start narrowing.
    allowed_users = db.relationship(
        "User", secondary=deployment_manifest_users, backref=db.backref("allowed_deployment_manifests", lazy="dynamic")
    )

    @property
    def is_helm(self):
        return self.source_type == "helm"

    @property
    def selected_chart_upload(self):
        """The uploaded chart this manifest deploys (upload source only)."""
        if not self.is_helm or self.helm_chart_source != "upload":
            return None
        return self.helm_chart_upload

    @property
    def chart_version_token(self):
        """The chart's part of the deploy version string (name@this). A Git
        chart's version is only known once it's read at deploy time, so its
        branch or tag stands in: a new commit is picked up by the next
        Deploy/Update, but isn't announced as an available update."""
        if self.helm_chart_source == "git" and self.helm_git_chart is not None:
            return self.helm_git_chart.git_ref
        return self.helm_chart_version

    @property
    def needs_chart(self):
        """What's missing before a Helm manifest can deploy, as a sentence, or
        None: its uploaded or Git chart was deleted, or the Git chart's
        repository was removed."""
        if not self.is_helm:
            return None
        if self.helm_chart_source == "upload" and self.helm_chart_upload_id is None:
            return "Needs a new chart: its uploaded chart was deleted. Edit it to pick one."
        if self.helm_chart_source == "git":
            if self.helm_git_chart_id is None:
                return "Needs a new chart: its Git chart was deleted. Edit it to pick one."
            if self.helm_git_chart.needs_repository:
                return (
                    f"Needs a new repository: {self.helm_git_chart.repository_name} was removed from Git Sources. "
                    "Edit the chart on Helm Charts to pick one."
                )
        return None

    def is_accessible_to(self, user):
        if user.has_permission("deployment_manifest.manage"):
            return True
        if not self.allowed_users:
            return True
        return user in self.allowed_users
