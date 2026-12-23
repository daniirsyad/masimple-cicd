import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import UUID

from app.extensions import db


class WorkflowRun(db.Model):
    """One "Run" click on a Workflow — advances through that Workflow's
    WorkflowSteps in order, one WorkflowStepRun at a time (see that model
    and app/services/workflow/worker.py, the orchestrator that drives this
    forward). Same "one row per trigger" role as BuildBatch/DeploymentRun,
    but unlike those, a WorkflowRun doesn't do any work itself — it only
    tracks which step is current and enqueues real BuildBatch/DeploymentRun
    rows for the underlying build/deploy workers to execute.
    """

    __tablename__ = "workflow_runs"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Null once the Workflow is deleted; workflow_name then keeps its name.
    workflow_id = db.Column(UUID(as_uuid=True), db.ForeignKey("workflows.id"), nullable=True)
    workflow_name = db.Column(db.String, nullable=True)
    # "waiting" (part of a run-in-order sequence, waits for after_run) /
    # "queued" (not yet started) / "running" / "success" / "failed" /
    # "completed_with_failures" (only reachable via an on_failure="continue"
    # step — see workflow.worker._advance) / "skipped" (a waiting run that
    # never started; skipped_reason says why).
    status = db.Column(db.String, default="queued", nullable=False)
    triggered_by = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    current_step_id = db.Column(UUID(as_uuid=True), db.ForeignKey("workflow_steps.id"), nullable=True)
    # Set the moment any step in this run fails, regardless of that step's
    # on_failure setting — distinguishes a clean "success" from a
    # "completed_with_failures" that only kept going because on_failure was
    # "continue" on the step(s) that actually failed.
    has_failed_step = db.Column(db.Boolean, default=False, nullable=False)
    started_at = db.Column(db.DateTime, nullable=True)
    finished_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    # Run in order (one click, several workflows): every run of the click
    # shares sequence_id; each but the first waits for after_run to finish
    # (workflow.worker._release_waiting_runs). sequence_on_failure is the
    # click's "If one fails" choice: "stop" skips the rest, "continue" doesn't.
    sequence_id = db.Column(UUID(as_uuid=True), nullable=True, index=True)
    sequence_position = db.Column(db.Integer, nullable=True)
    after_run_id = db.Column(UUID(as_uuid=True), db.ForeignKey("workflow_runs.id"), nullable=True)
    sequence_on_failure = db.Column(db.String, nullable=True)
    skipped_reason = db.Column(db.String, nullable=True)
    # "Run again from step N": the failed run this one carries on from. Its
    # earlier steps are copied here as "kept" step runs, and current_step_id
    # is set from the start to the step it begins at.
    retry_of_id = db.Column(UUID(as_uuid=True), db.ForeignKey("workflow_runs.id"), nullable=True, index=True)

    workflow = db.relationship("Workflow", backref=db.backref("runs", lazy="dynamic"))
    after_run = db.relationship("WorkflowRun", remote_side=[id], foreign_keys=[after_run_id])
    retry_of = db.relationship("WorkflowRun", remote_side=[id], foreign_keys=[retry_of_id])
    triggerer = db.relationship("User")
    current_step = db.relationship("WorkflowStep")

    @property
    def workflow_label(self):
        """Workflow name, or the name saved when it was deleted (see its delete route)."""
        if self.workflow is not None:
            return self.workflow.name
        return f"{self.workflow_name or 'Workflow'} (deleted)"

    def is_accessible_to(self, user):
        """A deleted workflow's runs have no allowed roles left: workflow.manage only."""
        if self.workflow is None:
            return user.has_permission("workflow.manage")
        return self.workflow.is_accessible_to(user)
