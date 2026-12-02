import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import UUID

from app.extensions import db


class HelmChartUpload(db.Model):
    """One uploaded chart archive (.tgz), shared by every Helm manifest whose
    chart source is "upload" and that picks it (DeploymentManifest.
    helm_chart_upload_id). Every version is kept, so picking an older one is
    how an uploaded chart rolls back. The same file is stored once (sha256),
    and a name + version always means one exact chart: uploading it again
    with different contents is refused (helm.stored_chart_upload).

    Stored in Postgres rather than on disk: charts are small (capped at
    MAX_CHART_UPLOAD_BYTES), and this way they survive container rebuilds
    and are backed up with everything else.
    """

    __tablename__ = "helm_chart_uploads"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Read from the archive's Chart.yaml, never typed in.
    chart_name = db.Column(db.String, nullable=False, index=True)
    chart_version = db.Column(db.String, nullable=False)
    filename = db.Column(db.String, nullable=False)
    sha256 = db.Column(db.String(64), nullable=False, unique=True)
    size_bytes = db.Column(db.Integer, nullable=False)
    # Deferred: lists of charts never load the archives themselves.
    data = db.deferred(db.Column(db.LargeBinary, nullable=False))
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    @property
    def label(self):
        return f"{self.chart_name} {self.chart_version}"
