"""The run page, the Recent runs list, and running again from the failed step."""
import re
from datetime import datetime, timedelta

import pytest

from app.blueprints.workflows.runs import describe_runs
from app.extensions import db
from app.models import (
    BuildBatch,
    Builder,
    DeploymentExecution,
    DeploymentManifest,
    DeploymentManifestVersionBinding,
    DeploymentRun,
    DeploymentServer,
    ImageBuild,
    Workflow,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepRun,
)
from app.services.workflow.worker import _tick, stop_run


@pytest.fixture
def ids(app):
    """Three deploy steps; the run worked through the first and failed on the second."""
    with app.app_context():
        server = DeploymentServer(name="prod", connection_type="kube")
        manifest = DeploymentManifest(name="web", yaml_content="kind: Pod", target_servers=[server])
        workflow = Workflow(name="Release")
        db.session.add_all([server, manifest, workflow])
        db.session.flush()
        steps = [
            WorkflowStep(workflow_id=workflow.id, order=n, step_type="deploy", on_failure="stop", selected_manifests=[manifest])
            for n in range(3)
        ]
        db.session.add_all(steps)
        db.session.flush()
        run = _failed_run(workflow, steps, manifest, server)
        db.session.commit()
        return {"workflow": workflow.id, "steps": [s.id for s in steps], "run": run.id, "manifest": manifest.id}


def _failed_run(workflow, steps, manifest, server):
    began = datetime.utcnow() - timedelta(minutes=9)
    run = WorkflowRun(workflow_id=workflow.id, status="failed", has_failed_step=True, started_at=began,
                      finished_at=began + timedelta(minutes=7, seconds=58), current_step_id=steps[1].id)
    db.session.add(run)
    db.session.flush()
    for step, status in zip(steps, ("success", "failed"), strict=False):
        deploy = DeploymentRun(action="deploy", status=status)
        db.session.add(deploy)
        db.session.flush()
        db.session.add(DeploymentExecution(run_id=deploy.id, manifest_id=manifest.id, server_id=server.id, status=status))
        db.session.add(WorkflowStepRun(workflow_run_id=run.id, workflow_step_id=step.id, step_order=step.order,
                                       step_type="deploy", status=status, deployment_run_id=deploy.id))
    return run


@pytest.fixture
def runner(perm_client):
    return perm_client("workflow.view", "workflow.run", "workflow.manage")


def _retry(client, run_id):
    return client.post(f"/workflows/runs/{run_id}/retry", follow_redirects=True).get_data(as_text=True)


def test_run_again_starts_at_the_failed_step_and_finishes_the_line(app, runner, ids):
    assert "Running again from step 2." in _retry(runner, ids["run"])
    _tick(app)
    with app.app_context():
        retry = WorkflowRun.query.filter_by(retry_of_id=ids["run"]).one()
        retry_id = retry.id
        assert [(s.workflow_step_id, s.status) for s in retry.step_runs] == [
            (ids["steps"][0], "kept"), (ids["steps"][1], "running"),
        ]
        assert db.session.get(WorkflowRun, ids["run"]).status == "failed"  # history stays

    for _ in range(2):
        with app.app_context():
            DeploymentRun.query.filter_by(status="queued").update({"status": "success"})
            db.session.commit()
        _tick(app)
    with app.app_context():
        retry = db.session.get(WorkflowRun, retry_id)
        assert retry.status == "success"
        assert [s.status for s in retry.step_runs] == ["kept", "success", "success"]
    assert "Finished from step 2 on" in runner.get(f"/workflows/runs/{retry_id}").get_data(as_text=True)
    assert "Run again, and it worked" in runner.get(f"/workflows/{ids['workflow']}").get_data(as_text=True)


def test_a_failed_run_is_run_again_only_once(app, runner, ids):
    _retry(runner, ids["run"])
    assert "already run again" in _retry(runner, ids["run"])
    with app.app_context():
        assert WorkflowRun.query.filter_by(retry_of_id=ids["run"]).count() == 1


def _swap_first_two(ids):
    first, second = (db.session.get(WorkflowStep, step_id) for step_id in ids["steps"][:2])
    first.order, second.order = second.order, first.order


def _take_first_off(ids):
    db.session.get(WorkflowStep, ids["steps"][0]).on_line = False


def _pause(ids):
    db.session.get(Workflow, ids["workflow"]).is_active = False


def _succeed(ids):
    db.session.get(WorkflowRun, ids["run"]).status = "success"


@pytest.mark.parametrize("change", [_swap_first_two, _take_first_off, _pause, _succeed])
def test_no_run_again_when_it_would_not_be_true(app, runner, ids, change):
    with app.app_context():
        change(ids)
        db.session.commit()
    assert f"/runs/{ids['run']}/retry" not in runner.get(f"/workflows/runs/{ids['run']}").get_data(as_text=True)
    assert "can&#39;t carry on" in _retry(runner, ids["run"])
    with app.app_context():
        assert WorkflowRun.query.count() == 1


def test_a_step_added_at_the_end_does_not_block_it(app, runner, ids):
    with app.app_context():
        db.session.add(WorkflowStep(workflow_id=ids["workflow"], order=3, step_type="deploy", on_failure="stop"))
        db.session.commit()
    assert "Running again from step 2." in _retry(runner, ids["run"])


def test_deleting_the_step_stops_a_retry_that_has_not_started(app, runner, ids):
    _retry(runner, ids["run"])
    page = runner.get(f"/workflows/{ids['workflow']}").get_data(as_text=True)
    revision = re.search(r'"revision": ?"(\w+)"', page).group(1)
    saved = runner.post(f"/workflows/{ids['workflow']}/steps", json={"revision": revision, "steps": {}, "line": [], "wires": {}})
    assert saved.status_code == 200, saved.json
    _tick(app)
    with app.app_context():
        assert WorkflowRun.query.filter_by(retry_of_id=ids["run"]).one().status == "failed"


def test_pages_say_what_happened(runner, ids):
    for url in (f"/workflows/{ids['workflow']}", f"/workflows/{ids['workflow']}/runs"):
        html = runner.get(url).get_data(as_text=True)
        assert "Stopped at step 2, Deploy" in html
        assert "web on prod failed to deploy." in html
        assert "took 7 min 58 s" in html
        assert "Run again from step 2" in html
    html = runner.get(f"/workflows/runs/{ids['run']}").get_data(as_text=True)
    assert "Step 1 won&#39;t run again" in html or "Step 1 won't run again" in html
    assert re.findall(r'data-status="(\w+)"', html) == ["success", "failed", "todo"]
    assert f"?step={ids['steps'][1]}" in html


def test_viewer_sees_runs_but_no_run_buttons(app, perm_client, ids):
    viewer = perm_client("workflow.view", "workflow.manage")
    for url in (f"/workflows/{ids['workflow']}", f"/workflows/runs/{ids['run']}"):
        html = viewer.get(url).get_data(as_text=True)
        assert "Stopped at step 2" in html
        assert "/retry" not in html
    assert viewer.post(f"/workflows/runs/{ids['run']}/retry").status_code == 403


def test_a_role_without_access_to_the_workflow_cannot_run_it_again(app, perm_client, ids):
    outsider = perm_client("workflow.view", "workflow.run")
    for response in (
        outsider.post(f"/workflows/runs/{ids['run']}/retry"),
        outsider.get(f"/workflows/{ids['workflow']}/runs"),
    ):
        assert response.status_code == 403


def test_status_snapshot_changes_only_when_the_run_does(app, runner, ids):
    def snapshot():
        return runner.get(f"/workflows/runs/{ids['run']}/status").json["snapshot"]

    before = snapshot()
    assert f'data-snapshot="{before}"' in runner.get(f"/workflows/runs/{ids['run']}").get_data(as_text=True)
    assert snapshot() == before
    with app.app_context():
        DeploymentExecution.query.filter_by(status="failed").update({"status": "success"})
        db.session.commit()
    assert snapshot() != before


def test_recent_runs_take_the_same_queries_for_one_run_and_four(app, runner, ids):
    def queries():
        header = runner.get(f"/workflows/{ids['workflow']}/runs").headers["Server-Timing"]
        return int(re.search(r"(\d+) queries", header).group(1))

    queries()  # warm the session's own lookups
    one = queries()
    with app.app_context():
        workflow = db.session.get(Workflow, ids["workflow"])
        manifest = db.session.get(DeploymentManifest, ids["manifest"])
        for _ in range(3):
            _failed_run(workflow, workflow.line_steps.all(), manifest, manifest.target_servers[0])
        db.session.commit()
    assert queries() == one


def test_the_list_refreshes_itself_only_while_a_run_is_going(app, runner, ids):
    url = f"/workflows/{ids['workflow']}/runs"
    assert "hx-get" not in runner.get(url).get_data(as_text=True)
    _retry(runner, ids["run"])
    html = runner.get(url).get_data(as_text=True)
    assert f'hx-get="{url}"' in html
    # Without this its links load the next page inside the list.
    assert 'hx-disinherit="hx-target hx-swap"' in html


def test_says_which_builds_a_deploy_would_use(app, runner, ids):
    with app.app_context():
        builder, batch = Builder(name="web"), BuildBatch(bump_type="minor", status="success")
        db.session.add_all([builder, batch])
        db.session.flush()
        manifest = db.session.get(DeploymentManifest, ids["manifest"])
        manifest.yaml_content = "image: {{SYS:VERSION}}"
        db.session.add(DeploymentManifestVersionBinding(manifest_id=manifest.id, builder_id=builder.id))
        for minute, tag in enumerate(("2.8.0", "2.9.0")):
            db.session.add(ImageBuild(batch_id=batch.id, builder_id=builder.id, branch_used="main", status="success",
                                      image_tag=f"reg:5000/shop/web:{tag}", created_at=datetime(2026, 1, 1, 0, minute)))
        db.session.commit()
    html = runner.get(f"/workflows/runs/{ids['run']}").get_data(as_text=True)
    assert "The next deploy uses the newest builds: web 2.9.0." in html


@pytest.fixture
def looping(app, ids):
    """A run going, with two step runs of the same step, as a run that kept
    starting its first step again left them. The first batch has a build going."""
    with app.app_context():
        run = WorkflowRun(workflow_id=ids["workflow"], status="queued")
        builder = Builder(name="api")
        db.session.add_all([run, builder])
        db.session.flush()
        for statuses in (("running", "queued"), ("queued", "queued")):
            batch = BuildBatch(bump_type="patch", status=statuses[0])
            db.session.add(batch)
            db.session.flush()
            db.session.add_all(ImageBuild(batch_id=batch.id, builder_id=builder.id, branch_used="main", status=s) for s in statuses)
            db.session.add(WorkflowStepRun(workflow_run_id=run.id, workflow_step_id=ids["steps"][0], step_order=0,
                                           step_type="build", status="running", batch_id=batch.id))
        # Someone else's, in the same queues.
        other = BuildBatch(bump_type="patch", status="queued")
        db.session.add(other)
        db.session.flush()
        db.session.add(ImageBuild(batch_id=other.id, builder_id=builder.id, branch_used="other", status="queued"))
        db.session.commit()
        return run.id


def test_stop_ends_the_run_and_cancels_only_its_own_queue(app, runner, looping):
    assert "Stop this run?" in runner.get(f"/workflows/runs/{looping}").get_data(as_text=True)
    page = runner.post(f"/workflows/runs/{looping}/stop", follow_redirects=True).get_data(as_text=True)
    assert "Run stopped." in page and "Stopped by" in page and "Stop this run?" not in page
    with app.app_context():
        run = db.session.get(WorkflowRun, looping)
        assert run.status == "failed" and {s.status for s in run.step_runs} == {"failed"}
        builds = [(b.branch_used, b.status) for b in ImageBuild.query]
        assert sorted(builds) == [("main", "failed")] * 3 + [("main", "running"), ("other", "queued")]
        before = WorkflowStepRun.query.count()
        _tick(app)
        assert WorkflowStepRun.query.count() == before
    assert "already ended" in runner.post(f"/workflows/runs/{looping}/stop", follow_redirects=True).get_data(as_text=True)


def test_a_step_started_many_times_is_shown_once(app, runner, ids, looping):
    runner.post(f"/workflows/runs/{looping}/stop")
    page = runner.get(f"/workflows/runs/{looping}").get_data(as_text=True)
    assert "Started 2 times" in page
    assert re.findall(r'aria-label="Step (\d)', page) == ["1", "2", "3"]
    with app.test_request_context():
        run = db.session.get(WorkflowRun, looping)
        [described] = describe_runs([run], run.workflow.line_steps.all())
        assert [step["status"] for step in described["steps"]] == ["failed", "todo", "todo"]
    assert "Running again from step 1." in _retry(runner, looping)


def test_stop_cancels_queued_deploys(app, runner, ids):
    _retry(runner, ids["run"])
    with app.app_context():
        _tick(app)
        run_id = WorkflowRun.query.filter_by(retry_of_id=ids["run"]).one().id
        assert DeploymentExecution.query.filter_by(status="queued").count() == 1
    runner.post(f"/workflows/runs/{run_id}/stop")
    with app.app_context():
        assert DeploymentExecution.query.filter_by(status="queued").count() == 0


def test_stop_needs_the_run_permission(app, perm_client, looping):
    client = perm_client("workflow.view", "workflow.manage")
    assert "Stop run" not in client.get(f"/workflows/runs/{looping}").get_data(as_text=True)
    assert client.post(f"/workflows/runs/{looping}/stop").status_code == 403


def test_stopped_while_reading_git_starts_nothing(app, ids, monkeypatch):
    import app.services.workflow.worker as worker

    with app.app_context():
        step = db.session.get(WorkflowStep, ids["steps"][0])
        step.step_type, step.auto_generate_build_metadata, step.require_review_before_build = "build", True, False
        run = WorkflowRun(workflow_id=ids["workflow"], status="queued")
        db.session.add(run)
        db.session.commit()
        monkeypatch.setattr(worker, "resolve_step_builders", lambda step: [Builder(name="api", default_branch="main")])
        monkeypatch.setattr(Builder, "missing_links", lambda self: [])

        def slow_git(*args, **kwargs):
            assert stop_run(run.id, "Stopped by someone.")

        monkeypatch.setattr(worker, "compute_build_prefill", slow_git)
        _tick(app)
        db.session.refresh(run)
        assert run.status == "failed"
        assert BuildBatch.query.count() == 0
