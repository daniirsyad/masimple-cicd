"""KubernetesProvider: a deploy only applies (it never waits for pods: a
pod check does, see app/services/deployment/pod_check.py), the pod-problem
lookup a pod check uses (_pod_fail_fast_reason), and the live-status limit.
"""
import json
import subprocess

import pytest

import app.services.deployment.kubernetes_provider as kp_module
from app.services.deployment.kubernetes_provider import KubernetesProvider

DEPLOYMENT_YAML = (
    '{"apiVersion": "apps/v1", "kind": "Deployment", '
    '"metadata": {"name": "app-abc", "namespace": "prod"}}'
)


@pytest.fixture
def provider():
    return KubernetesProvider(kubeconfig="fake-kubeconfig-yaml")


def _completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _pods_json(reason=None, in_container=True):
    """A `kubectl get pods -o json` payload with a single pod, whose one
    container (or init container, when in_container=False) is either
    healthy (reason=None) or waiting with the given reason.
    """
    container_status = {"state": {"running": {}}} if reason is None else {"state": {"waiting": {"reason": reason}}}
    key = "containerStatuses" if in_container else "initContainerStatuses"
    other_key = "initContainerStatuses" if in_container else "containerStatuses"
    return json.dumps(
        {"items": [{"metadata": {"name": "pod-1"}, "status": {key: [container_status], other_key: []}}]}
    )



class TestDeployDoesNotWait:
    def test_apply_runs_only_kubectl_apply(self, provider, monkeypatch):
        calls = []
        monkeypatch.setattr(subprocess, "run", lambda args, **k: calls.append(args[1:]) or _completed(stdout="ok\n"))
        result = provider.apply(DEPLOYMENT_YAML)
        assert result.success is True
        assert calls == [["apply", "-f", "-"]]

    def test_restart_is_delete_then_apply(self, provider, monkeypatch):
        calls = []
        monkeypatch.setattr(subprocess, "run", lambda args, **k: calls.append(args[1]) or _completed())
        assert provider.restart(DEPLOYMENT_YAML).success is True
        assert calls == ["delete", "apply"]


class TestPodFailFastReason:
    @pytest.mark.parametrize("reason", sorted(kp_module.FAIL_FAST_WAITING_REASONS))
    def test_each_fail_fast_reason_is_detected(self, provider, monkeypatch, reason):
        monkeypatch.setattr(
            subprocess, "run", lambda *a, **k: _completed(returncode=0, stdout=_pods_json(reason=reason))
        )

        detected_reason, pod_name = provider._pod_fail_fast_reason(namespace="prod", match_labels={"app": "demo"})

        assert detected_reason == reason
        assert pod_name == "pod-1"

    def test_healthy_pod_is_not_flagged(self, provider, monkeypatch):
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(returncode=0, stdout=_pods_json(reason=None)))

        reason, pod_name = provider._pod_fail_fast_reason(namespace="prod", match_labels={"app": "demo"})

        assert reason is None
        assert pod_name is None

    def test_init_container_fail_fast_is_detected(self, provider, monkeypatch):
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **k: _completed(
                returncode=0, stdout=_pods_json(reason="CreateContainerConfigError", in_container=False)
            ),
        )

        reason, pod_name = provider._pod_fail_fast_reason(namespace=None, match_labels={"app": "demo"})

        assert reason == "CreateContainerConfigError"
        assert pod_name == "pod-1"


class TestLiveStatusTimeout:
    """The background live-status check gets its own, longer limit than the
    Test connection button, passed to kubectl too so a slow cluster fails
    with kubectl's message instead of being killed at 10s."""

    def test_get_live_status_uses_the_live_status_limit(self, monkeypatch):
        seen = {}

        def fake_run(args, **kwargs):
            seen["args"], seen["timeout"] = args, kwargs["timeout"]
            return subprocess.CompletedProcess(args, 0, stdout="deployment.apps/web\n", stderr="")

        monkeypatch.setattr(kp_module.subprocess, "run", fake_run)
        assert KubernetesProvider("kubeconfig").get_live_status("kind: Deployment\n") == "live"
        assert f"--request-timeout={kp_module.LIVE_STATUS_TIMEOUT_SECONDS}s" in seen["args"]
        assert seen["timeout"] > kp_module.LIVE_STATUS_TIMEOUT_SECONDS > kp_module.TEST_CONNECTION_TIMEOUT_SECONDS
