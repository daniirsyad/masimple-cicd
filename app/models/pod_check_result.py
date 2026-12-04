import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.extensions import db


class PodCheckResult(db.Model):
    """One manifest on one server within a PodCheck. The manifest/server
    links are nulled when either is deleted; the names stay for history."""

    __tablename__ = "pod_check_results"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    check_id = db.Column(UUID(as_uuid=True), db.ForeignKey("pod_checks.id"), nullable=False, index=True)
    manifest_id = db.Column(UUID(as_uuid=True), db.ForeignKey("deployment_manifests.id"), nullable=True)
    server_id = db.Column(UUID(as_uuid=True), db.ForeignKey("deployment_servers.id"), nullable=True)
    manifest_name = db.Column(db.String, nullable=False)
    server_name = db.Column(db.String, nullable=False)
    # "queued" / "success" / "failed".
    status = db.Column(db.String, default="queued", nullable=False)
    # One plain sentence: "3 of 3 workloads ready" or why not.
    message = db.Column(db.Text, nullable=True)
    # [{kind, name, namespace, ready, desired, ok, reason}] per workload.
    workloads = db.Column(JSONB, nullable=True)
    checked_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    check = db.relationship(
        "PodCheck", backref=db.backref("results", lazy="dynamic", order_by=created_at, cascade="all, delete-orphan")
    )
    manifest = db.relationship("DeploymentManifest")
    server = db.relationship("DeploymentServer")

    @property
    def manifest_label(self):
        return self.manifest_name if self.manifest_id else f"{self.manifest_name} (deleted)"

    @property
    def server_label(self):
        return self.server_name if self.server_id else f"{self.server_name} (deleted)"

    def public(self):
        """JSON for the check dialog and the workflow run page."""
        return {
            "manifest": self.manifest_label,
            "server": self.server_label,
            "status": self.status,
            "message": self.message,
            "workloads": self.workloads or [],
        }
