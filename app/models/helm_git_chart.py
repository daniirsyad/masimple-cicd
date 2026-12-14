import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import UUID

from app.extensions import db


class HelmGitChart(db.Model):
    """A chart folder in a registered Repository, shared by every Helm
    manifest whose chart source is "git" and that picks it (DeploymentManifest.
    helm_git_chart_id). Nothing is stored but where it is: each deploy reads
    the folder at `git_ref` fresh (helm_git.read_git_chart), so a branch
    deploys its newest commit and a tag stays fixed.

    repository_id is emptied when the Repository is removed from Git Sources;
    the chart then needs a new one (needs_repository) before it can deploy.
    """

    __tablename__ = "helm_git_charts"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repository_id = db.Column(UUID(as_uuid=True), db.ForeignKey("repositories.id"), nullable=True, index=True)
    repository = db.relationship("Repository")
    # Saved so the chart still reads sensibly after its repository is removed.
    repository_name = db.Column(db.String, nullable=False)
    git_ref = db.Column(db.String, nullable=False)
    # The folder holding Chart.yaml, relative to the repository root ("" = root).
    chart_path = db.Column(db.String, nullable=False, default="")
    # Read from Chart.yaml when added or edited, never typed in.
    chart_name = db.Column(db.String, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    @property
    def needs_repository(self):
        return self.repository_id is None

    @property
    def where(self):
        """"folder x on main", for list rows and dropdowns."""
        folder = f"folder {self.chart_path} " if self.chart_path else ""
        return f"{folder}on {self.git_ref}"
