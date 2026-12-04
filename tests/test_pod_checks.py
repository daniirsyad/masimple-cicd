"""Pod checks (app/services/deployment/pod_check.py): the readiness rule, the
queued check with its wait, the manual routes, and the workflow "check"
step. The cluster is faked by patching KubernetesProvider."""
import json

import pytest

from app.extensions import db
from app.models import (
    DeploymentExecution,
    DeploymentManifest,
    DeploymentRun,
    DeploymentServer,
    PodCheck,
    PodCheckResult,
    Workflow,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepRun,
)
from app.services.deployment import pod_check as pod_check_module
from app.services.deployment.kubernetes_provider import KubernetesProvider, workload_readiness
from app.services.deployment.pod_check import enqueue_pod_check, run_pod_check
from app.services.workflow.worker import _tick, enqueue_workflow_run
from app.utils.crypto import encrypt

DEPLOYMENT_YAML = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: shop
spec:
  replicas: 2
  selector:
    matchLabels:
      app: web
---
apiVersion: v1
kind: Service
metadata:
  name: web
"""


def _deployment(ready, replicas=2, updated=None, generation=1, observed=1):
    return {
        "kind": "Deployment",
        "metadata": {"name": "web", "generation": generation},
        "spec": {"replicas": replicas},
        "status": {
            "readyReplicas": ready,
            "updatedReplicas": ready if updated is None else updated,
            "observedGeneration": observed,
        },
    }


class TestWorkloadReadiness:
    def test_all_ready(self):
        assert workload_readiness("Deployment", _deployment(2)) == (2, 2, True, None)

    def test_some_not_ready(self):
        assert workload_readiness("Deployment", _deployment(1)) == (1, 2, False, "1 of 2 pods ready")

    def test_old_pods_still_ready_but_not_updated(self):
        assert workload_readiness("Deployment", _deployment(2, updated=1))[2] is False

    def test_rollout_not_seen_by_controller_yet(self):
        ok, reason = workload_readiness("Deployment", _deployment(2, generation=3, observed=2))[2:]
        assert not ok and "rolling out" in reason

    def test_scaled_to_zero_is_not_running(self):
        ok, reason = workload_readiness("Deployment", _deployment(0, replicas=0))[2:]
        assert not ok and "scaled to 0" in reason

    def test_missing(self):
        assert workload_readiness("Deployment", None)[2:] == (False, "not found on the cluster")

    def test_daemonset(self):
        live = {"metadata": {}, "status": {"desiredNumberScheduled": 3, "numberReady": 3, "updatedNumberScheduled": 3}}
        assert workload_readiness("DaemonSet", live) == (3, 3, True, None)


class TestCheckWorkloads:
    def test_reads_only_workloads_and_adds_pod_problem(self, monkeypatch):
        monkeypatch.setattr(KubernetesProvider, "get_live_objects", lambda self, y, namespace=None: [_deployment(0)])
        monkeypatch.setattr(
            KubernetesProvider, "_pod_fail_fast_reason", lambda self, ns, labels: ("CrashLoopBackOff", "web-1")
        )
        [workload] = KubernetesProvider("kubeconfig").check_workloads(DEPLOYMENT_YAML)
        assert workload["kind"] == "Deployment" and workload["namespace"] == "shop"
        assert workload["ok"] is False
        assert workload["pod_problem"] == "pod web-1 is CrashLoopBackOff"


@pytest.fixture
def deployed(app):
    """Manifest "shop" deployed on kube1, plus an api server target."""
    with app.app_context():
        kube = DeploymentServer(name="kube1", connection_type="kube", encrypted_credentials=encrypt("kubeconfig"))
        agent = DeploymentServer(
            name="agent1", connection_type="api",
            encrypted_credentials=encrypt(json.dumps({"api_url": "http://x", "token": "t"})),
        )
        manifest = DeploymentManifest(name="shop", yaml_content=DEPLOYMENT_YAML)
        manifest.target_servers = [kube]
        db.session.add_all([kube, agent, manifest])
        db.session.flush()
        run = DeploymentRun(status="success", action="deploy")
        db.session.add(run)
        db.session.flush()
        db.session.add(DeploymentExecution(
            run_id=run.id, manifest_id=manifest.id, server_id=kube.id, status="success", rendered_yaml=DEPLOYMENT_YAML
        ))
        db.session.commit()
        return {"manifest": manifest.id, "kube": kube.id, "agent": agent.id}


def _fake_cluster(monkeypatch, *answers):
    """check_workloads returns each answer in turn (the last one repeats)."""
    calls = []

    def fake(self, manifest_yaml, namespace=None):
        calls.append(manifest_yaml)
        return answers[min(len(calls), len(answers)) - 1]

    monkeypatch.setattr(KubernetesProvider, "check_workloads", fake)
    monkeypatch.setattr(pod_check_module, "RECHECK_INTERVAL_SECONDS", 0)
    return calls


def _workload(ok, pod_problem=None):
    return {"kind": "Deployment", "name": "web", "namespace": "shop", "ready": 2 if ok else 1, "desired": 2,
            "ok": ok, "reason": None if ok else "1 of 2 pods ready", "pod_problem": pod_problem}


def _check(app, manifest_id, wait_seconds=0):
    with app.app_context():
        check = enqueue_pod_check([db.session.get(DeploymentManifest, manifest_id)], None, wait_seconds)
        run_pod_check(check.id)
        check = db.session.get(PodCheck, check.id)
        return check.status, [(r.status, r.message) for r in check.results]


class TestRunPodCheck:
    def test_running(self, app, deployed, monkeypatch):
        _fake_cluster(monkeypatch, [_workload(True)])
        assert _check(app, deployed["manifest"]) == ("success", [("success", "1 of 1 workload ready.")])

    def test_not_ready_checked_once_fails(self, app, deployed, monkeypatch):
        calls = _fake_cluster(monkeypatch, [_workload(False)], [_workload(True)])
        status, results = _check(app, deployed["manifest"])
        assert status == "failed" and "1 of 2 pods ready" in results[0][1]
        assert len(calls) == 1

    def test_waits_until_ready(self, app, deployed, monkeypatch):
        calls = _fake_cluster(monkeypatch, [_workload(False)], [_workload(True)])
        assert _check(app, deployed["manifest"], wait_seconds=60)[0] == "success"
        assert len(calls) == 2

    def test_shows_in_progress_while_waiting(self, app, deployed, monkeypatch):
        seen = []

        def fake(self, manifest_yaml, namespace=None):
            with app.app_context():
                seen.append(PodCheckResult.query.one().status)
            return [_workload(len(seen) > 1)]

        monkeypatch.setattr(KubernetesProvider, "check_workloads", fake)
        monkeypatch.setattr(pod_check_module, "RECHECK_INTERVAL_SECONDS", 0)
        assert _check(app, deployed["manifest"], wait_seconds=60)[0] == "success"
        assert seen == ["queued", "queued"]  # not marked failed while it can still wait

    def test_crash_looping_pod_stops_the_wait(self, app, deployed, monkeypatch):
        calls = _fake_cluster(monkeypatch, [_workload(False, "pod web-1 is CrashLoopBackOff")], [_workload(True)])
        status, results = _check(app, deployed["manifest"], wait_seconds=60)
        assert status == "failed" and "CrashLoopBackOff" in results[0][1]
        assert len(calls) == 1

    def test_not_deployed_and_unsupported_servers(self, app, deployed, monkeypatch):
        _fake_cluster(monkeypatch, [_workload(True)])
        with app.app_context():
            manifest = db.session.get(DeploymentManifest, deployed["manifest"])
            manifest.target_servers.append(db.session.get(DeploymentServer, deployed["agent"]))
            db.session.commit()
        status, results = _check(app, deployed["manifest"])
        assert status == "failed"
        assert ("failed", "Not deployed here.") in results

    def test_no_target_servers_fails_straight_away(self, app):
        with app.app_context():
            manifest = DeploymentManifest(name="lonely", yaml_content="kind: Pod")
            db.session.add(manifest)
            db.session.commit()
            check = enqueue_pod_check([manifest], None)
            assert check.status == "failed" and "target server" in check.error

    def test_deleted_manifest_keeps_its_name(self, app, deployed, perm_client):
        with app.app_context():
            check = enqueue_pod_check([db.session.get(DeploymentManifest, deployed["manifest"])], None)
            check_id = check.id
        client = perm_client("deployment_manifest.manage")
        client.post(f"/deployment-manifests/{deployed['manifest']}/delete")
        with app.app_context():
            run_pod_check(check_id)
            [result] = db.session.get(PodCheck, check_id).results.all()
            assert result.manifest_label == "shop (deleted)"
            assert result.message == "Its manifest or server was deleted."


class TestRoutes:
    def test_start_and_read_a_check(self, app, deployed, perm_client):
        # Servers are role-restricted; deployment_server.manage sees them all.
        client = perm_client("deployment_manifest.view", "deployment.check", "deployment_server.manage")
        response = client.post("/deployment-manifests/pod-checks", data={"manifest_ids": [str(deployed["manifest"])]})
        assert response.status_code == 200
        status_url = response.get_json()["status_url"]
        data = client.get(status_url).get_json()
        assert data["status"] == "queued"
        assert data["results"][0]["manifest"] == "shop"

    def test_wait_choice_is_used(self, app, deployed, perm_client):
        client = perm_client("deployment_manifest.view", "deployment.check", "deployment_server.manage")
        data = {"manifest_ids": [str(deployed["manifest"])], "wait_seconds": "300"}
        assert client.post("/deployment-manifests/pod-checks", data=data).status_code == 200
        with app.app_context():
            assert PodCheck.query.one().wait_seconds == 300

    def test_wait_must_be_one_of_the_choices(self, app, deployed, perm_client):
        client = perm_client("deployment_manifest.view", "deployment.check", "deployment_server.manage")
        data = {"manifest_ids": [str(deployed["manifest"])], "wait_seconds": "99999"}
        assert client.post("/deployment-manifests/pod-checks", data=data).status_code == 400

    def test_dialog_offers_the_wait_choices(self, app, deployed, perm_client):
        client = perm_client("deployment_manifest.view", "deployment.check")
        page = client.get("/deployment-manifests/").data
        assert b'id="pod-check-wait"' in page and b'<option value="600">Up to 10 minutes</option>' in page

    def _status_after_check(self, app, deployed, monkeypatch, client, workloads):
        _fake_cluster(monkeypatch, workloads)
        response = client.post("/deployment-manifests/pod-checks", data={"manifest_ids": [str(deployed["manifest"])]})
        status_url = response.get_json()["status_url"]
        with app.app_context():
            run_pod_check(PodCheck.query.one().id)
        return client.get(status_url).get_json()["results"][0]

    def test_open_pods_link_goes_to_the_workloads_namespace(self, app, deployed, perm_client, monkeypatch):
        client = perm_client(
            "deployment_manifest.view", "deployment.check", "deployment_server.manage", "deployment_pod.view"
        )
        result = self._status_after_check(app, deployed, monkeypatch, client, [_workload(True)])
        assert result["pods_url"] == f"/deployment-pods/{deployed['kube']}?namespace=shop"

    def test_no_namespace_opens_all_namespaces(self, app, deployed, perm_client, monkeypatch):
        client = perm_client(
            "deployment_manifest.view", "deployment.check", "deployment_server.manage", "deployment_pod.view"
        )
        workload = dict(_workload(True), namespace=None)
        result = self._status_after_check(app, deployed, monkeypatch, client, [workload])
        assert result["pods_url"] == f"/deployment-pods/{deployed['kube']}"

    def test_no_link_without_cluster_access(self, app, deployed, perm_client, monkeypatch):
        client = perm_client("deployment_manifest.view", "deployment.check", "deployment_server.manage")
        result = self._status_after_check(app, deployed, monkeypatch, client, [_workload(True)])
        assert result["pods_url"] is None

    def test_needs_the_permission(self, app, deployed, perm_client):
        client = perm_client("deployment_manifest.view")
        response = client.post("/deployment-manifests/pod-checks", data={"manifest_ids": [str(deployed["manifest"])]})
        assert response.status_code == 403

    def test_button_only_for_holders(self, app, deployed, perm_client):
        client = perm_client("deployment_manifest.view")
        assert b"check-one-btn" not in client.get("/deployment-manifests/").data

    def test_button_shown_with_permission(self, app, deployed, perm_client):
        client = perm_client("deployment_manifest.view", "deployment.check")
        assert b"check-one-btn" in client.get("/deployment-manifests/").data


class TestWorkflowCheckStep:
    def test_add_check_step(self, app, deployed, perm_client):
        client = perm_client("workflow.view", "workflow.manage")
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.commit()
            workflow_id = workflow.id
        response = client.post(f"/workflows/{workflow_id}/steps/check", data={
            "manifest_ids": [str(deployed["manifest"])], "wait_seconds": "300", "on_failure": "stop",
        })
        assert response.status_code == 302
        with app.app_context():
            step = WorkflowStep.query.filter_by(workflow_id=workflow_id).one()
            assert step.step_type == "check" and step.check_wait_seconds == 300
        assert b"Check pods of" in client.get(f"/workflows/{workflow_id}").data

    def test_step_follows_its_check(self, app, deployed, monkeypatch, perm_client):
        _fake_cluster(monkeypatch, [_workload(True)])
        with app.app_context():
            workflow = Workflow(name="wf")
            db.session.add(workflow)
            db.session.flush()
            step = WorkflowStep(workflow_id=workflow.id, order=0, step_type="check", on_failure="stop")
            step.selected_manifests = [db.session.get(DeploymentManifest, deployed["manifest"])]
            db.session.add(step)
            db.session.commit()
            run = enqueue_workflow_run(workflow, None)
            run_id = run.id

        _tick(app)
        with app.app_context():
            step_run = WorkflowStepRun.query.filter_by(workflow_run_id=run_id).one()
            assert step_run.status == "running" and step_run.pod_check_id is not None
            check_id = step_run.pod_check_id
            run_pod_check(check_id)

        _tick(app)
        with app.app_context():
            assert db.session.get(WorkflowRun, run_id).status == "success"
            assert PodCheckResult.query.filter_by(check_id=check_id).one().status == "success"

        client = perm_client("workflow.view", "workflow.manage")
        assert b"shop on kube1: 1 of 1 workload ready." in client.get(f"/workflows/runs/{run_id}").data
        [step] = client.get(f"/workflows/runs/{run_id}/status").get_json()["step_runs"]
        assert step["step_type"] == "check" and step["check_results"][0]["status"] == "success"


class TestAfterADeploy:
    """A deploy doesn't wait for pods: its run page offers a check instead."""

    def _run_id(self, app):
        with app.app_context():
            return DeploymentRun.query.one().id

    def test_run_page_offers_check_pods(self, app, deployed, perm_client):
        client = perm_client("deployment_run.view", "deployment.check")
        page = client.get(f"/deployment-runs/{self._run_id(app)}").data
        assert b'class="check-run-btn' in page and str(deployed["manifest"]).encode() in page
        assert b'id="pod-check-modal"' in page

    def test_not_without_the_permission(self, app, deployed, perm_client):
        client = perm_client("deployment_run.view")
        assert b'class="check-run-btn' not in client.get(f"/deployment-runs/{self._run_id(app)}").data

    def test_not_for_a_stop(self, app, deployed, perm_client):
        with app.app_context():
            DeploymentRun.query.one().action = "stop"
            db.session.commit()
        client = perm_client("deployment_run.view", "deployment.check")
        assert b'class="check-run-btn' not in client.get(f"/deployment-runs/{self._run_id(app)}").data

    def test_bot_message_says_pods_were_not_checked(self, app, deployed, monkeypatch):
        from app.services.bot_shared import PODS_NOT_CHECKED_NOTE
        from app.services.telegram import helpers as telegram_helpers

        sent = []
        monkeypatch.setattr(telegram_helpers, "notify_user", lambda user, text: sent.append(text) or True)
        with app.app_context():
            run = DeploymentRun.query.one()
            run.triggered_by = None
            assert telegram_helpers.notify_deploy_finished(run) is False  # no one to tell
            from app.models import User
            user = User(username="u1", password_hash="x", is_active=True)
            db.session.add(user)
            db.session.flush()
            run.triggered_by = user.id
            telegram_helpers.notify_deploy_finished(run)
        assert sent and sent[0].endswith(PODS_NOT_CHECKED_NOTE)
