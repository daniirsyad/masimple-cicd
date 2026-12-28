"""Deployment Map: what is shown to whom, and reading a cluster's pods.
The cluster is faked by replacing cluster_map.provider_for_server."""
import json
import subprocess

import pytest

from app.extensions import db
from app.models import DeploymentExecution, DeploymentManifest, DeploymentRun, DeploymentServer, Role
from app.services.deployment import cluster_map
from app.services.deployment.kubernetes_provider import KubernetesProvider

YAML = """apiVersion: apps/v1
kind: Deployment
metadata: {name: web, namespace: shop}
spec: {selector: {matchLabels: {app: web}}}
"""
VIEW = "deployment_pod.view"


def _items(pod_status, ready=0, host="shop.example.test"):
    labels = {"app": "web"}
    return [
        {"kind": "Deployment", "metadata": {"name": "web", "namespace": "shop", "generation": 1},
         "spec": {"replicas": 1, "selector": {"matchLabels": labels}, "template": {"metadata": {"labels": labels}}},
         "status": {"readyReplicas": ready, "updatedReplicas": 1, "observedGeneration": 1}},
        {"kind": "Pod", "metadata": {"name": "web-1", "namespace": "shop", "labels": labels}, "status": pod_status},
        # Same labels in another namespace: someone else's.
        {"kind": "Pod", "metadata": {"name": "other", "namespace": "else", "labels": labels}, "status": pod_status},
        {"kind": "Pod", "metadata": {"name": "old", "namespace": "shop", "labels": labels}, "status": {"phase": "Failed"}},
        {"kind": "Service", "metadata": {"name": "svc", "namespace": "shop"}, "spec": {"selector": labels}},
        {"kind": "Ingress", "metadata": {"name": "in", "namespace": "shop"}, "spec": {
            "tls": [{"hosts": [host]}],
            "rules": [{"host": host, "http": {"paths": [{"backend": {"service": {"name": "svc"}}}]}}]}},
    ]


READY = {"phase": "Running", "containerStatuses": [{"ready": True, "restartCount": 2, "state": {"running": {}}}]}
CRASHING = {"phase": "Running", "containerStatuses": [{
    "ready": False, "restartCount": 9, "state": {"waiting": {"reason": "CrashLoopBackOff"}},
    "lastState": {"terminated": {"reason": "OOMKilled"}}}]}


@pytest.fixture
def cluster(monkeypatch):
    """Set cluster["items"] (or an exception) as what kubectl answers."""
    state = {"items": _items(READY, ready=1), "reads": 0}

    class Provider:
        def everything_running(self):
            state["reads"] += 1
            if isinstance(state["items"], Exception):
                raise state["items"]
            return state["items"]

        def helm_release_manifest(self, release, namespace):
            return state.get("helm")

    monkeypatch.setattr(cluster_map, "provider_for_server", lambda server: Provider())
    cluster_map._reads.clear()
    cluster_map._shapes.clear()
    return state


@pytest.fixture
def deployed(app):
    """App "shop" on "mine" and "theirs", and stopped on "stopped"."""
    with app.app_context():
        servers = [DeploymentServer(name=name, connection_type="kube") for name in ("mine", "theirs", "stopped")]
        manifest = DeploymentManifest(name="shop", yaml_content=YAML, target_servers=servers[:1])
        db.session.add_all([*servers, manifest])
        db.session.flush()
        for server in servers:
            run = DeploymentRun(status="success", action="stop" if server.name == "stopped" else "deploy")
            db.session.add(run)
            db.session.flush()
            db.session.add(DeploymentExecution(
                run_id=run.id, manifest_id=manifest.id, server_id=server.id, status="success", rendered_yaml=YAML,
                resolved_version_string="default=org/shop:DEV.1.2.3.1",
            ))
        db.session.commit()
        return {"manifest": str(manifest.id), **{server.name: server.id for server in servers}}


def _allow(app, *names):
    with app.app_context():
        role = Role.query.filter_by(name="PermClientRole").one()
        for server in DeploymentServer.query.filter(DeploymentServer.name.in_(names)):
            server.allowed_roles.append(role)
        db.session.commit()


def _clusters(client):
    page = client.get("/deployment-map/").get_data(as_text=True)
    return {c["name"]: c for c in json.loads(page.split('id="deployment-map-data">')[1].split("</script>")[0])}


def test_needs_the_permission(noperm_client, deployed):
    for path in ("/deployment-map/", "/deployment-map/status", f"/deployment-map/{deployed['mine']}/live"):
        assert noperm_client.get(path).status_code == 403


def test_shows_only_servers_the_viewer_may_see(app, perm_client, deployed, cluster):
    client = perm_client(VIEW)
    assert _clusters(client) == {}
    _allow(app, "mine", "stopped")
    clusters = _clusters(client)
    assert set(clusters) == {"mine", "stopped"}
    [card] = clusters["mine"]["cards"]
    assert (card["name"], card["version"], card["namespace"], card["workloads"]) == ("shop", "1.2.3", "shop", ["web"])
    assert clusters["stopped"]["cards"] == []
    assert cluster["reads"] == 0  # the page itself never waits for a cluster
    assert client.get(f"/deployment-map/{deployed['theirs']}/live").status_code == 403


def test_actions_need_their_permission_and_every_target_server(app, perm_client, deployed):
    client = perm_client(VIEW, "deployment.restart")
    _allow(app, "mine")
    [card] = _clusters(client)["mine"]["cards"]
    assert card["restart"] == {"servers": ["mine"], "rolling": False, "to": None} and not card["canCheck"]
    with app.app_context():
        # A restart would now also touch a server this person can't use.
        manifest = DeploymentManifest.query.one()
        manifest.target_servers.append(db.session.get(DeploymentServer, deployed["theirs"]))
        db.session.commit()
    assert not _clusters(client)["mine"]["cards"][0]["restart"]


def test_restart_from_the_map_returns_to_it(app, perm_client, deployed):
    client = perm_client(VIEW, "deployment.restart")
    _allow(app, "mine")
    answer = client.post("/deployment-manifests/restart", data={"manifest_ids": deployed["manifest"], "from": "map"})
    assert answer.location.rstrip("/") == "/deployment-map"
    answer = client.post("/deployment-manifests/restart", data={"manifest_ids": deployed["manifest"], "from": "//evil"})
    assert answer.location.rstrip("/") == "/deployment-manifests"


def _live(app, perm_client, deployed):
    client = perm_client(VIEW)
    _allow(app, "mine")
    return client.get(f"/deployment-map/{deployed['mine']}/live").get_json()


def test_live_pods_and_address(app, perm_client, deployed, cluster):
    live = _live(app, perm_client, deployed)["apps"][deployed["manifest"]]
    [web] = live["workloads"]
    assert web["ok"] and web["trouble"] == ""
    assert web["pods"] == [{"name": "web-1", "state": "ready", "why": "", "restarts": 2}]
    assert live["urls"] == ["https://shop.example.test"]


def _workload(name, namespace, image="org/x:v1.2.3", **labels):
    return {"kind": "Deployment", "metadata": {"name": name, "namespace": namespace, "labels": labels},
            "spec": {"replicas": 0, "template": {"spec": {"containers": [{"image": image}]}}}}


def test_live_lists_apps_not_deployed_from_here(app, perm_client, deployed, cluster):
    chart = {"app.kubernetes.io/instance": "monitoring"}
    cluster["items"] += [
        _workload("web", "else"),  # our app's name, in a namespace we didn't deploy it to
        _workload("grafana", "ops", **chart), _workload("agent", "ops", image="org/agent:2.0.0", **chart),
        _workload("pinned", "ops", image="org/x@sha256:abc"),
        _workload("coredns", "kube-system"),
    ]
    live = _live(app, perm_client, deployed)
    assert list(live["apps"]) == [deployed["manifest"]]
    assert [(o["namespace"], o["name"], o["version"], [w["name"] for w in o["workloads"]]) for o in live["others"]] == [
        ("else", "web", "1.2.3", ["web"]),
        ("ops", "monitoring", "", ["grafana", "agent"]),
        ("ops", "pinned", "", ["pinned"]),
    ]


def test_live_says_why_a_pod_fails(app, perm_client, deployed, cluster):
    cluster["items"] = _items(CRASHING, host="*.example.test")
    live = _live(app, perm_client, deployed)["apps"][deployed["manifest"]]
    assert live["workloads"][0]["trouble"] == "web keeps running out of memory"
    assert live["urls"] == []  # a wildcard isn't somewhere to go


def test_live_missing_workload_is_trouble(app, perm_client, deployed, cluster):
    cluster["items"] = []
    live = _live(app, perm_client, deployed)["apps"][deployed["manifest"]]
    assert live["workloads"][0]["trouble"].startswith("web is ")


def test_unreachable_cluster_is_said_and_not_asked_again_at_once(app, perm_client, deployed, cluster):
    cluster["items"] = RuntimeError("a warning\nUnable to connect to the server")
    assert _live(app, perm_client, deployed) == {"apps": {}, "error": "Unable to connect to the server"}
    with app.app_context():
        server = db.session.get(DeploymentServer, deployed["mine"])
        assert cluster_map.read_cluster(server, [])["error"]
        # Someone else is reading it: nobody waits a second time.
        cluster_map._reads.clear()
        cluster_map._reading.add(server.id)
        try:
            assert cluster_map.read_cluster(server, []) is None
        finally:
            cluster_map._reading.discard(server.id)
    assert cluster["reads"] == 1


def test_helm_release(app, perm_client, deployed, cluster):
    with app.app_context():
        for execution in DeploymentExecution.query:
            execution.helm_release_name, execution.helm_namespace, execution.rendered_yaml = "rel", "shop", "a: 1"
        db.session.commit()
    live = _live(app, perm_client, deployed)["apps"][deployed["manifest"]]
    assert "isn't on the cluster" in live["workloads"][0]["trouble"]
    cluster["helm"] = YAML.replace(", namespace: shop", "")
    cluster_map._reads.clear()
    with app.app_context():
        execution = DeploymentExecution.query.filter_by(server_id=deployed["mine"]).one()
        answer = cluster_map.read_cluster(execution.server, [execution])
    assert answer["apps"][deployed["manifest"]]["workloads"][0]["ok"]


@pytest.mark.parametrize("stderr, reads", [
    ('ingresses.networking.k8s.io is forbidden: User "x" cannot list resource "ingresses"', True),
    ('pods is forbidden: User "x" cannot list resource "pods"', False),
])
def test_only_missing_ingress_rights_are_forgiven(monkeypatch, stderr, reads):
    done = subprocess.CompletedProcess([], 1, stdout='{"items": [{"kind": "Pod"}]}', stderr=stderr)
    monkeypatch.setattr(KubernetesProvider, "_run_kubectl", lambda *args, **kwargs: done)
    provider = KubernetesProvider("kubeconfig")
    if reads:
        assert provider.everything_running() == [{"kind": "Pod"}]
    else:
        with pytest.raises(RuntimeError, match="pods is forbidden"):
            provider.everything_running()
