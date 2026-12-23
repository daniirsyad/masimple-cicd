import html
import re
from datetime import datetime, timedelta

import pytest
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.models import DeploymentExecution, DeploymentManifest, DeploymentRun, DeploymentServer, Permission, Role, User

RUNS_PASSWORD = "RunsPass123!"


@pytest.fixture
def runs_user(app):
    with app.app_context():
        permission = Permission(code="deployment_run.view", description="view runs")
        db.session.add(permission)
        role = Role(name="RunsViewer", description="Test runs viewer role")
        role.permissions = [permission]
        db.session.add(role)
        db.session.flush()

        user = User(
            username="runs_test", password_hash=generate_password_hash(RUNS_PASSWORD), is_active=True, role_id=role.id
        )
        db.session.add(user)
        db.session.commit()
        return user.id


@pytest.fixture
def runs_client(client, runs_user):
    client.post("/login", data={"username": "runs_test", "password": RUNS_PASSWORD}, follow_redirects=True)
    return client


def _text(response):
    """What the page's <main> says, without tags or line breaks."""
    main = re.search(r"<main.*?</main>", response.get_data(as_text=True), re.S).group(0)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", main)).split())


def _make_run_with_execution(status="success", manifest_name="m1", server_name="srv1"):
    manifest = DeploymentManifest(name=manifest_name, yaml_content="image: nginx")
    server = DeploymentServer(name=server_name, connection_type="kube")
    db.session.add_all([manifest, server])
    db.session.flush()
    run = DeploymentRun(status=status)
    db.session.add(run)
    db.session.flush()
    execution = DeploymentExecution(
        run_id=run.id, manifest_id=manifest.id, server_id=server.id, status=status, log="some log output"
    )
    db.session.add(execution)
    db.session.commit()
    return run, execution, manifest, server


class TestPermissionGating:
    def test_index_requires_permission(self, noperm_client):
        assert noperm_client.get("/deployment-runs/").status_code == 403

    def test_status_requires_permission(self, noperm_client):
        assert noperm_client.get("/deployment-runs/status").status_code == 403


class TestIndex:
    def test_lists_runs(self, runs_client, app):
        with app.app_context():
            _make_run_with_execution()

        response = runs_client.get("/deployment-runs/")
        assert response.status_code == 200
        assert "Deployed m1 on srv1" in _text(response)

    def test_run_with_no_executions_still_reads(self, runs_client, app):
        with app.app_context():
            run = DeploymentRun(status="queued")
            db.session.add(run)
            db.session.commit()

        response = runs_client.get("/deployment-runs/")
        assert response.status_code == 200
        assert "Waiting to deploy a manifest" in _text(response)

    def test_filters_by_status(self, runs_client, app):
        with app.app_context():
            _make_run_with_execution(status="success", manifest_name="m-success")
            _make_run_with_execution(status="failed", manifest_name="m-failed")

        response = runs_client.get("/deployment-runs/?status=failed")
        assert response.status_code == 200
        assert "Couldn't deploy m-failed on srv1" in _text(response)
        assert "m-success" not in _text(response)

    def test_filters_by_manifest(self, runs_client, app):
        with app.app_context():
            run1, _e1, manifest1, _s1 = _make_run_with_execution(manifest_name="m-one")
            run2, _e2, _manifest2, _s2 = _make_run_with_execution(manifest_name="m-two")
            run1_id, run2_id, manifest1_id = run1.id, run2.id, manifest1.id

        response = runs_client.get(f"/deployment-runs/?manifest_id={manifest1_id}")
        assert response.status_code == 200
        body = response.data.decode()
        assert f"/deployment-runs/{run1_id}" in body
        assert f"/deployment-runs/{run2_id}" not in body


class TestDetail:
    def test_shows_executions_and_logs(self, runs_client, app):
        with app.app_context():
            run, _execution, manifest, server = _make_run_with_execution()
            run_id = run.id

        response = runs_client.get(f"/deployment-runs/{run_id}")
        assert response.status_code == 200
        assert b"m1" in response.data
        assert b"srv1" in response.data
        assert b"some log output" in response.data

    def test_standalone_run_title_shows_manifest_name(self, runs_client, app):
        with app.app_context():
            run, _execution, _manifest, _server = _make_run_with_execution(manifest_name="my-app")
            run_id = run.id

        response = runs_client.get(f"/deployment-runs/{run_id}")
        assert response.status_code == 200
        assert "Deployed my-app on srv1" in _text(response)

    def test_group_run_title_still_shows_group_name(self, runs_client, app):
        with app.app_context():
            manifest = DeploymentManifest(name="m1", yaml_content="image: nginx")
            server = DeploymentServer(name="srv1", connection_type="kube")
            db.session.add_all([manifest, server])
            db.session.flush()
            run = DeploymentRun(status="success", group_name="grp1")
            db.session.add(run)
            db.session.flush()
            db.session.add(DeploymentExecution(run_id=run.id, manifest_id=manifest.id, server_id=server.id, status="success"))
            db.session.commit()
            run_id = run.id

        response = runs_client.get(f"/deployment-runs/{run_id}")
        assert response.status_code == 200
        assert "Deployed grp1 on srv1" in _text(response)

    def test_404_for_unknown_run(self, runs_client):
        import uuid

        response = runs_client.get(f"/deployment-runs/{uuid.uuid4()}")
        assert response.status_code == 404

    def test_shows_placeholder_when_manifest_was_deleted(self, runs_client, app):
        with app.app_context():
            server = DeploymentServer(name="srv1", connection_type="kube")
            db.session.add(server)
            db.session.flush()
            run = DeploymentRun(status="success")
            db.session.add(run)
            db.session.flush()
            db.session.add(DeploymentExecution(run_id=run.id, manifest_id=None, server_id=server.id, status="success"))
            db.session.commit()
            run_id = run.id

        response = runs_client.get(f"/deployment-runs/{run_id}")
        assert response.status_code == 200
        assert b"Manifest (deleted)" in response.data


class TestStatusEndpoint:
    def test_reports_idle_when_nothing_running(self, runs_client):
        response = runs_client.get("/deployment-runs/status")
        assert response.status_code == 200
        data = response.get_json()
        assert data["busy"] is False
        assert data["running"] is None
        assert data["queue"] == []

    def test_reports_running_execution_with_progress(self, runs_client, app):
        with app.app_context():
            run, execution, _manifest, _server = _make_run_with_execution(status="running")
            execution.log = "log tail here"
            db.session.commit()

        response = runs_client.get("/deployment-runs/status")
        data = response.get_json()
        assert data["busy"] is True
        assert data["running"]["manifest"] == "m1"
        assert data["running"]["server"] == "srv1"
        assert "log tail here" in data["running"]["log_tail"]
        assert data["running"]["progress"] == {"total": 1, "finished": 0, "succeeded": 0}

    def test_running_execution_with_deleted_manifest_shows_placeholder(self, runs_client, app):
        with app.app_context():
            server = DeploymentServer(name="srv1", connection_type="kube")
            db.session.add(server)
            db.session.flush()
            run = DeploymentRun(status="running")
            db.session.add(run)
            db.session.flush()
            db.session.add(DeploymentExecution(run_id=run.id, manifest_id=None, server_id=server.id, status="running"))
            db.session.commit()

        response = runs_client.get("/deployment-runs/status")
        data = response.get_json()
        assert data["running"]["manifest"] == "Manifest (deleted)"


class TestSentences:
    """One run after another of the same app on the same server, oldest first."""

    def _runs(self, *rows):
        manifest = DeploymentManifest(name="checkout", yaml_content="image: x")
        server = DeploymentServer(name="staging", connection_type="kube")
        db.session.add_all([manifest, server])
        db.session.flush()
        # Midday yesterday, so the rows can't straddle a day.
        start = datetime.utcnow().replace(hour=6, minute=0) - timedelta(days=1)
        for i, (action, status, version, log) in enumerate(rows):
            at = start + timedelta(minutes=i)
            run = DeploymentRun(action=action, status=status, created_at=at)
            db.session.add(run)
            db.session.flush()
            db.session.add(DeploymentExecution(
                run_id=run.id, manifest_id=manifest.id, server_id=server.id, status=status, created_at=at, log=log,
                started_at=at, finished_at=at + timedelta(seconds=41),
                resolved_version_string=version and f"default=shop/checkout:DEV.{version}.231226",
            ))
        db.session.commit()

    def test_says_what_changed(self, runs_client, app):
        with app.app_context():
            self._runs(
                ("deploy", "success", "2.7.4", ""), ("deploy", "success", "2.8.0", ""), ("deploy", "success", "2.8.0", ""),
                ("deploy", "failed", "2.9.0", "applying\nerror: secret not found\n\nDeploy failed: kubectl exited with code 1"),
                ("stop", "success", None, ""), ("deploy", "success", "2.9.0", ""),
            )
        text = _text(runs_client.get("/deployment-runs/"))
        for sentence in (
            "Deployed checkout 2.7.4 on staging", "Updated checkout from 2.7.4 to 2.8.0 on staging",
            "Deployed checkout 2.8.0 again on staging", "Couldn't update checkout from 2.8.0 to 2.9.0 on staging",
            "Stopped checkout on staging", "Deployed checkout 2.9.0 on staging",
        ):
            assert sentence in text
        assert "error: secret not found" in text
        assert "The last version that deployed there is 2.8.0." in text
        assert "41 s" in text

    def test_folds_repeats_and_keeps_their_links(self, runs_client, app):
        with app.app_context():
            self._runs(("deploy", "success", "1.0.0", ""), *[("restart", "success", "1.0.0", "")] * 3)
            ids = [str(run.id) for run in DeploymentRun.query]
        response = runs_client.get("/deployment-runs/")
        assert _text(response).count("Restarted checkout") == 1
        assert "3 times in a row" in _text(response)
        assert all(f"/deployment-runs/{run_id}" in response.get_data(as_text=True) for run_id in ids)

    @pytest.mark.parametrize("query, found", [
        ("q=CHECK", True), ("q=2.8.0", True), ("q=nothing", False), ("q=%25", False), ("when=7", True),
        ("date_to=2020-01-01", False), ("status=failed", False),
    ])
    def test_filters(self, runs_client, app, query, found):
        with app.app_context():
            self._runs(("deploy", "success", "2.8.0", ""))
        text = _text(runs_client.get(f"/deployment-runs/?{query}"))
        assert ("Deployed checkout" in text) is found
        assert ("No runs match." in text) is not found
