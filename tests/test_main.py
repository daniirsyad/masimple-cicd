import pytest
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.models import (
    BuildBatch,
    DeploymentExecution,
    DeploymentManifest,
    DeploymentRun,
    DeploymentServer,
    ErrorLog,
    ImageBuild,
    Permission,
    Role,
    User,
    Version,
    VersionType,
    Workflow,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepRun,
)

DASHBOARD_PASSWORD = "DashboardPass123!"


@pytest.fixture
def dashboard_user(app):
    """A role with every Image Builder + Deployment module view permission,
    so all of the home page's conditional sections render at once."""
    with app.app_context():
        codes = [
            "builder.view",
            "version.view",
            "image.view",
            "documentation.edit",
            "logs.view",
            "deployment_server.view",
            "deployment_manifest.view",
            "deployment_run.view",
        ]
        permissions = [Permission(code=code, description=code) for code in codes]
        db.session.add_all(permissions)
        role = Role(name="DashboardViewer", description="Test dashboard role")
        role.permissions = permissions
        db.session.add(role)
        db.session.flush()

        user = User(
            username="dashboard_test",
            password_hash=generate_password_hash(DASHBOARD_PASSWORD),
            is_active=True,
            role_id=role.id,
        )
        db.session.add(user)
        db.session.commit()
        return user.id


@pytest.fixture
def dashboard_client(client, dashboard_user):
    client.post(
        "/login", data={"username": "dashboard_test", "password": DASHBOARD_PASSWORD}, follow_redirects=True
    )
    return client


@pytest.fixture
def workflow_review_client(client, app):
    with app.app_context():
        # workflow.manage too, not just workflow.run — Workflow.is_accessible_to
        # only allows a workflow.manage holder or an explicitly allowed_roles
        # member, and these tests' workflows are created with no allowed_roles.
        permissions = [Permission(code=code, description=code) for code in ("workflow.run", "workflow.manage")]
        db.session.add_all(permissions)
        role = Role(name="WorkflowReviewer", description="Test workflow reviewer role")
        role.permissions = permissions
        db.session.add(role)
        db.session.flush()
        user = User(
            username="workflow_reviewer",
            password_hash=generate_password_hash(DASHBOARD_PASSWORD),
            is_active=True,
            role_id=role.id,
        )
        db.session.add(user)
        db.session.commit()
    client.post(
        "/login", data={"username": "workflow_reviewer", "password": DASHBOARD_PASSWORD}, follow_redirects=True
    )
    return client


def _batch(status="success"):
    version_type = VersionType(name="DEV")
    db.session.add(version_type)
    db.session.flush()
    version = Version(name="svc", version_type_id=version_type.id)
    db.session.add(version)
    db.session.flush()
    batch = BuildBatch(
        version_id=version.id, full_version_string="DEV.0.0.1.010101010101", bump_type="patch", status=status
    )
    db.session.add(batch)
    db.session.flush()
    return batch


class TestHome:
    def test_sections_are_hidden_without_the_matching_permission(self, noperm_client):
        response = noperm_client.get("/")
        assert response.status_code == 200
        body = response.data.decode()
        for text in (
            "Latest builds", "Recent activity", "Nothing is building", "Nothing is deploying",
            "Build an image", "Run a workflow", "All clear",
        ):
            assert text not in body

    def test_sections_are_shown_with_the_matching_permissions(self, dashboard_client):
        body = dashboard_client.get("/").data.decode()
        for text in (
            "Latest builds", "Recent activity", "Nothing is building", "Nothing is deploying", "All clear",
        ):
            assert text in body
        # View-only: no buttons for things this role can't do.
        assert "Build an image" not in body

    def test_action_buttons_need_the_action_permission(self, perm_client):
        body = perm_client("builder.view", "builder.build", "workflow.view", "workflow.run").get("/").data.decode()
        assert "Build an image" in body
        assert "Run a workflow" in body
        assert "/deployment-manifests" not in body

    def test_latest_builds_lists_the_latest_batch(self, dashboard_client, app):
        with app.app_context():
            _batch()
            db.session.commit()
        body = dashboard_client.get("/").data.decode()
        assert "svc 0.0.1" in body
        assert "DEV.0.0.1.010101010101" in body

    def test_errors_replace_the_all_clear_line(self, dashboard_client, app):
        with app.app_context():
            db.session.add(ErrorLog(source="test", message="boom"))
            db.session.commit()
        body = dashboard_client.get("/").data.decode()
        assert "Boom" in body and "1 time this week" in body
        assert "All clear" not in body

    def test_running_and_queued_builds_show_in_the_build_lane(self, dashboard_client, app):
        with app.app_context():
            batch = _batch(status="running")
            db.session.add_all(ImageBuild(batch_id=batch.id, branch_used="main", status=s) for s in ("running", "queued"))
            db.session.commit()
        body = dashboard_client.get("/").data.decode()
        # Its Builder isn't one this user may see (here: deleted), so no name.
        assert "Building an image" in body
        assert "svc 0.0.1, 1 in the queue" in body

    def test_running_deploy_names_only_what_the_user_may_see(self, dashboard_client, app):
        with app.app_context():
            manifest = DeploymentManifest(name="secret-app", yaml_content="image: nginx")
            server = DeploymentServer(name="srv1", connection_type="kube")
            run = DeploymentRun(status="running", action="restart")
            db.session.add_all([manifest, server, run])
            db.session.flush()
            db.session.add(
                DeploymentExecution(run_id=run.id, manifest_id=manifest.id, server_id=server.id, status="running")
            )
            db.session.commit()
            hidden = not manifest.is_accessible_to(User.query.filter_by(username="dashboard_test").one())
        body = dashboard_client.get("/").data.decode()
        assert "Restarting " in body
        assert ("secret-app" not in body) == hidden


class TestAwaitingReviewNotification:
    def test_hidden_without_workflow_run_permission(self, dashboard_client, app):
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            step = WorkflowStep(workflow_id=workflow.id, order=0, step_type="build")
            db.session.add(step)
            db.session.flush()
            run = WorkflowRun(workflow_id=workflow.id, status="running")
            db.session.add(run)
            db.session.flush()
            step_run = WorkflowStepRun(
                workflow_run_id=run.id,
                workflow_step_id=step.id,
                step_order=0,
                step_type="build",
                status="awaiting_review",
            )
            db.session.add(step_run)
            db.session.commit()

        response = dashboard_client.get("/")
        assert b"waiting for your review" not in response.data

    def test_shown_with_workflow_run_permission(self, workflow_review_client, app):
        with app.app_context():
            workflow = Workflow(name="Needs Review Workflow")
            db.session.add(workflow)
            db.session.flush()
            step = WorkflowStep(workflow_id=workflow.id, order=0, step_type="build")
            db.session.add(step)
            db.session.flush()
            run = WorkflowRun(workflow_id=workflow.id, status="running")
            db.session.add(run)
            db.session.flush()
            step_run = WorkflowStepRun(
                workflow_run_id=run.id,
                workflow_step_id=step.id,
                step_order=0,
                step_type="build",
                status="awaiting_review",
            )
            db.session.add(step_run)
            db.session.commit()

        response = workflow_review_client.get("/")
        body = response.data.decode()
        assert "1 build is waiting for your review" in body
        assert "Needs Review Workflow" in body

    def test_not_shown_once_approved(self, workflow_review_client, app):
        with app.app_context():
            workflow = Workflow(name="Already Approved Workflow")
            db.session.add(workflow)
            db.session.flush()
            step = WorkflowStep(workflow_id=workflow.id, order=0, step_type="build")
            db.session.add(step)
            db.session.flush()
            run = WorkflowRun(workflow_id=workflow.id, status="running")
            db.session.add(run)
            db.session.flush()
            step_run = WorkflowStepRun(
                workflow_run_id=run.id, workflow_step_id=step.id, step_order=0, step_type="build", status="running"
            )
            db.session.add(step_run)
            db.session.commit()

        response = workflow_review_client.get("/")
        assert b"waiting for your review" not in response.data


def test_every_page_loads_the_loading_feedback_script(noperm_client):
    """js/loading.js (button spinners + top progress bar) is loaded in base.html's head."""
    html = noperm_client.get("/").data.decode()
    head = html[: html.index("</head>")]
    assert "js/loading.js" in head


def test_timeago_reads_like_a_person_would_say_it():
    from datetime import datetime, timedelta

    from app.utils.timezone import time_ago

    now = datetime(2026, 11, 27, 12, 0, 0)
    assert time_ago(None) == ""
    assert time_ago(now - timedelta(seconds=20), now) == "just now"
    assert time_ago(now - timedelta(minutes=5), now) == "5 min ago"
    assert time_ago(now - timedelta(hours=1), now) == "1 hour ago"
    assert time_ago(now - timedelta(hours=26), now) == "yesterday"
    assert time_ago(now - timedelta(days=4), now) == "4 days ago"


def test_status_word_turns_codes_into_words():
    from app.utils.status_words import status_word

    assert status_word("partial_failure") == "Partly failed"
    assert status_word("completed_with_failures") == "Finished with failures"
    assert status_word("something_new") == "something_new"
