import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import UUID

from app.extensions import db


class PodCheck(db.Model):
    """A read-only "are its pods running?" check of some manifests on their
    target servers. Deliberately not a DeploymentRun: those count toward
    "is it deployed", and a check must never change that. Queued here and
    run by app/services/deployment/pod_check.py's worker; one PodCheckResult
    per manifest and server, made when it is queued.
    """

    __tablename__ = "pod_checks"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # "queued" / "running" / "success" (every pair running) / "failed".
    status = db.Column(db.String, default="queued", nullable=False)
    # How long to keep re-checking pods that aren't ready yet; 0 = check once.
    wait_seconds = db.Column(db.Integer, default=0, nullable=False)
    triggered_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    error = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    started_at = db.Column(db.DateTime, nullable=True)
    finished_at = db.Column(db.DateTime, nullable=True)

    triggerer = db.relationship("User")
