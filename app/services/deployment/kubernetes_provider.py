import base64
import json
import os
import subprocess
import tempfile
from typing import Any

import yaml

from app.services.deployment.base import DeploymentProvider, DeployResult
from app.services.deployment.helm import (
    HelmError,
    helm_session,
    live_status_from_json,
    prepare_chart,
)

POD_LIST_TIMEOUT_SECONDS = 15
POD_LOGS_TIMEOUT_SECONDS = 30
POD_LOG_TAIL_LINES = 500

KUBECTL_PATH = os.environ.get("KUBECTL_PATH", "kubectl")
TEST_CONNECTION_TIMEOUT_SECONDS = 10
# The background live-status check (worker._refresh_live_status). Longer than
# the Test connection button's limit: nobody is waiting on it, and a busy API
# server or a manifest with many resources can take more than 10s. kubectl is
# told the same limit (--request-timeout) so a slow cluster fails with
# kubectl's own message; the hard kill just after is only a backstop.
LIVE_STATUS_TIMEOUT_SECONDS = 30
APPLY_TIMEOUT_SECONDS = 120

# The kinds `kubectl rollout restart` understands, and a pod check reads.
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet"}

# A container `state.waiting.reason` in this set means the workload is never
# going to recover on its own — the kubelet only sets these after at least
# one real failed attempt (a failed pull, or a crash-and-restart), so there's
# no flakiness from reacting on first sight. A pod check seeing one of these
# stops waiting for that workload.
FAIL_FAST_WAITING_REASONS = {
    "CrashLoopBackOff",
    "ImagePullBackOff",
    "ErrImagePull",
    "InvalidImageName",
    "CreateContainerConfigError",
    "CreateContainerError",
}


def workload_readiness(kind, live_object):
    """(ready, desired, ok, reason) for one Deployment/StatefulSet/DaemonSet,
    from its live object (None = not on the cluster). Ready means the
    controller has seen the latest spec and every wanted pod is updated and
    ready. A workload scaled to 0 isn't running, so it isn't ok either."""
    if live_object is None:
        return 0, 0, False, "not found on the cluster"
    metadata = live_object.get("metadata") or {}
    spec = live_object.get("spec") or {}
    status = live_object.get("status") or {}
    if kind == "DaemonSet":
        desired = status.get("desiredNumberScheduled") or 0
        ready = status.get("numberReady") or 0
        updated = status.get("updatedNumberScheduled") or 0
    else:
        desired = spec.get("replicas", 1)
        ready = status.get("readyReplicas") or 0
        updated = status.get("updatedReplicas") or 0
    if desired == 0:
        return 0, 0, False, "scaled to 0, nothing running"
    if (status.get("observedGeneration") or 0) < (metadata.get("generation") or 0):
        return ready, desired, False, "a change is still rolling out"
    if ready < desired or updated < desired:
        return ready, desired, False, f"{ready} of {desired} pods ready"
    return ready, desired, True, None


class KubernetesProvider(DeploymentProvider):
    """Shells out to `kubectl` against a stored kubeconfig, rather than a
    hand-rolled Kubernetes REST client — same precedent as
    app/services/build/engine.py shelling out to `docker buildx build` /
    `kaniko-executor` instead of reimplementing their protocols. `kubectl
    apply` already handles API discovery, namespacing, and merge semantics
    correctly for arbitrary manifest YAML (including multi-document YAML),
    which a raw `requests`-based client would otherwise have to reimplement
    from scratch for every resource kind.
    """

    def __init__(self, kubeconfig):
        if not kubeconfig:
            raise ValueError("KubernetesProvider requires a kubeconfig.")
        self.kubeconfig = kubeconfig

    def _run_kubectl(self, args, input_text=None, timeout=APPLY_TIMEOUT_SECONDS):
        # Written fresh per call (not cached) — same one-shot-tempfile
        # approach as KanikoBuildEngine._write_docker_config, so a stale
        # config never lingers on disk between calls.
        with tempfile.TemporaryDirectory() as config_dir:
            config_path = os.path.join(config_dir, "kubeconfig.yaml")
            with open(config_path, "w") as config_file:
                config_file.write(self.kubeconfig)

            env = {**os.environ, "KUBECONFIG": config_path}
            return subprocess.run(
                [KUBECTL_PATH, *args],
                input=input_text,
                capture_output=True,
                text=True,
                env=env,
                timeout=timeout,
            )

    def test_connection(self):
        try:
            process = self._run_kubectl(
                ["cluster-info", "--request-timeout=10s"], timeout=TEST_CONNECTION_TIMEOUT_SECONDS
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not reach cluster: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl cluster-info failed.")
        return True

    def apply(self, manifest_yaml):
        try:
            process = self._run_kubectl(["apply", "-f", "-"], input_text=manifest_yaml)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(
                success=False, log=log, error=f"kubectl apply exited with code {process.returncode}"
            )

        return DeployResult(success=True, log=log)

    def delete(self, manifest_yaml):
        try:
            # --ignore-not-found: a resource already gone (e.g. removed by
            # hand outside MASIMPLE CICD) shouldn't fail the stop — the end state
            # ("not present") is what we actually wanted.
            process = self._run_kubectl(["delete", "-f", "-", "--ignore-not-found=true"], input_text=manifest_yaml)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(
                success=False, log=log, error=f"kubectl delete exited with code {process.returncode}"
            )
        return DeployResult(success=True, log=log)

    def restart(self, manifest_yaml):
        """Tears down and reapplies exactly what's already applied — a
        delete() of `manifest_yaml` followed by an apply() of the same
        text, rather than `kubectl rollout restart -f -`. Deliberately not
        that: rollout restart only understands Deployment/DaemonSet/
        StatefulSet, so any manifest that also declares Services/ConfigMaps/
        etc. alongside a restartable workload used to report per-resource
        errors for those other kinds even though the actual workload
        restart succeeded. delete()+apply() work uniformly across whatever
        resource kinds the manifest actually contains. Trade-off: this is a
        real teardown-then-recreate, not a live rolling recycle — there's a
        genuine gap with nothing running in between, unlike a rollout
        restart's zero-downtime pod-by-pod replacement.
        """
        delete_result = self.delete(manifest_yaml)
        if not delete_result.success:
            return delete_result

        apply_result = self.apply(manifest_yaml)
        combined_log = delete_result.log + "\n" + apply_result.log
        return DeployResult(success=apply_result.success, log=combined_log, error=apply_result.error)

    def _rollout_targets(self, manifest_yaml, default_namespace=None):
        """[(kind, name, namespace_or_None, match_labels), ...] for every
        Deployment/StatefulSet/DaemonSet document in `manifest_yaml`, in
        document order: the workloads a pod check reads and helm_restart()
        restarts. Unparsable YAML yields an empty list rather than raising.

        `match_labels` is `spec.selector.matchLabels` (a dict), used by
        `_pod_fail_fast_reason()` to find this target's own pods; empty
        (absent, or only `matchExpressions`) skips that lookup.
        """
        targets = []
        try:
            documents = yaml.safe_load_all(manifest_yaml)
            for doc in documents:
                if not isinstance(doc, dict):
                    continue
                if doc.get("kind") not in WORKLOAD_KINDS:
                    continue
                metadata = doc.get("metadata") or {}
                name = metadata.get("name")
                if name:
                    spec = doc.get("spec") or {}
                    match_labels = (spec.get("selector") or {}).get("matchLabels") or {}
                    targets.append((doc["kind"], name, metadata.get("namespace") or default_namespace, match_labels))
        except yaml.YAMLError:
            return []
        return targets

    def _pod_fail_fast_reason(self, namespace, match_labels):
        """(reason, pod_name) for the first pod matching `match_labels`
        whose container (or init container) is waiting on one of
        FAIL_FAST_WAITING_REASONS — (None, None) if nothing bad is found.

        This is a best-effort supplementary probe: any error running or
        parsing `kubectl get pods` (including a nonzero exit) is treated the
        same as "nothing found" rather than raised — it only adds a reason
        to a workload already found not ready. It's also poll-based
        sampling, not a watch, so a container that flaps in and out of a bad
        state between polls can in principle be missed; acceptable, not
        something this needs to solve.
        """
        selector = ",".join(f"{key}={value}" for key, value in sorted(match_labels.items()))
        args = ["get", "pods", "-l", selector, "-o", "json"]
        if namespace:
            args += ["-n", namespace]

        try:
            process = self._run_kubectl(args, timeout=POD_LIST_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            return None, None
        if process.returncode != 0:
            return None, None

        try:
            items = json.loads(process.stdout).get("items", [])
        except json.JSONDecodeError:
            return None, None

        for pod in items:
            status = pod.get("status") or {}
            statuses = status.get("containerStatuses", []) + status.get("initContainerStatuses", [])
            for container_status in statuses:
                reason = ((container_status.get("state") or {}).get("waiting") or {}).get("reason")
                if reason in FAIL_FAST_WAITING_REASONS:
                    return reason, (pod.get("metadata") or {}).get("name")
        return None, None

    def get_live_status(self, manifest_yaml):
        try:
            process = self._run_kubectl(
                ["get", "-f", "-", "-o", "name", f"--request-timeout={LIVE_STATUS_TIMEOUT_SECONDS}s"],
                input_text=manifest_yaml, timeout=LIVE_STATUS_TIMEOUT_SECONDS + 5,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not check live status: {exc}") from None

        if process.returncode == 0:
            return "live"
        if "NotFound" in process.stderr:
            return "missing"
        raise RuntimeError(process.stderr.strip() or "kubectl get failed.")

    def get_live_objects(self, manifest_yaml, namespace=None):
        """The live objects for the resources named in `manifest_yaml` that
        exist on the cluster (missing ones are just left out). Read-only.
        `namespace` is for documents without one (a Helm release's)."""
        args = ["get", "-f", "-", "-o", "json", "--ignore-not-found"]
        if namespace:
            args += ["-n", namespace]
        try:
            process = self._run_kubectl(
                args,
                input_text=manifest_yaml, timeout=POD_LIST_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not read from the cluster: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl get failed.")
        if not process.stdout.strip():
            return []
        # kubectl prints a List for several objects but a bare object for one,
        # and one JSON document per input file chunk in some versions.
        objects: list = []
        decoder = json.JSONDecoder()
        text, position = process.stdout, 0
        while position < len(text):
            while position < len(text) and text[position].isspace():
                position += 1
            if position >= len(text):
                break
            parsed, position = decoder.raw_decode(text, position)
            objects.extend(parsed.get("items", []) if parsed.get("kind") == "List" else [parsed])
        return objects

    def check_workloads(self, manifest_yaml, namespace=None):
        """[{kind, name, namespace, ready, desired, ok, reason, pod_problem}]
        for every Deployment/StatefulSet/DaemonSet in `manifest_yaml`, read
        from the cluster. `pod_problem` names a pod stuck in a state it
        won't leave on its own (CrashLoopBackOff etc.), when one is seen
        on a workload that isn't ready. Read-only."""
        targets = self._rollout_targets(manifest_yaml, default_namespace=namespace)
        if not targets:
            return []
        live = {
            (obj.get("kind"), (obj.get("metadata") or {}).get("name")): obj
            for obj in self.get_live_objects(manifest_yaml, namespace=namespace)
        }
        results = []
        for kind, name, target_namespace, match_labels in targets:
            obj = live.get((kind, name))
            ready, desired, ok, reason = workload_readiness(kind, obj)
            pod_problem = None
            if not ok and obj is not None and match_labels:
                pod_reason, pod_name = self._pod_fail_fast_reason(target_namespace, match_labels)
                if pod_reason:
                    pod_problem = f"pod {pod_name} is {pod_reason}"
            results.append({
                "kind": kind, "name": name, "namespace": target_namespace,
                "ready": ready, "desired": desired, "ok": ok, "reason": reason, "pod_problem": pod_problem,
            })
        return results

    def diff(self, manifest_yaml):
        """What `kubectl apply` of `manifest_yaml` would change: "" when
        nothing would. A server-side dry run; changes nothing."""
        try:
            process = self._run_kubectl(["diff", "-f", "-"], input_text=manifest_yaml, timeout=POD_LIST_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not compare with the cluster: {exc}") from None
        # Exit 0 = no differences, 1 = differences, anything else = an error.
        if process.returncode > 1:
            raise RuntimeError(process.stderr.strip() or "kubectl diff failed.")
        return process.stdout

    def list_pods(self, namespace=None):
        """[{name, namespace, phase, ready, restarts, node, created_at}, ...]
        — namespace=None lists across every namespace (--all-namespaces).
        """
        args = ["get", "pods", "-o", "json"]
        args += ["-n", namespace] if namespace else ["--all-namespaces"]

        try:
            process = self._run_kubectl(args, timeout=POD_LIST_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not list pods: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl get pods failed.")

        pods = []
        for item in json.loads(process.stdout).get("items", []):
            metadata = item.get("metadata", {})
            status = item.get("status", {})
            containers = status.get("containerStatuses", [])
            pods.append(
                {
                    "name": metadata.get("name"),
                    "namespace": metadata.get("namespace"),
                    "phase": status.get("phase"),
                    "ready": f"{sum(1 for c in containers if c.get('ready'))}/{len(containers)}",
                    "restarts": sum(c.get("restartCount", 0) for c in containers),
                    "node": item.get("spec", {}).get("nodeName"),
                    "created_at": metadata.get("creationTimestamp"),
                }
            )
        return pods

    def pod_logs(self, namespace, pod_name, container=None):
        args = ["logs", pod_name, "-n", namespace, f"--tail={POD_LOG_TAIL_LINES}"]
        if container:
            args += ["-c", container]

        try:
            process = self._run_kubectl(args, timeout=POD_LOGS_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not fetch logs: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl logs failed.")
        return process.stdout

    def stream_pod_logs(self, namespace, pod_name, container=None):
        """Yields decoded stdout lines from `kubectl logs -f` as they're
        written — used by the SSE log-tail endpoint
        (deployment_pods.routes.pod_logs_stream) in place of pod_logs()'s
        one-shot tail, so watching a pod's logs live no longer means
        re-spawning kubectl (and a fresh kubeconfig auth handshake) every few
        seconds. Unlike `_run_kubectl`, this uses `Popen` directly since the
        process must stay alive for the generator's lifetime rather than
        being waited on immediately; the `finally` block tears it down
        whenever the generator is closed (client disconnect, or the SSE
        route's own request ending), same lifetime pattern as the
        `tempfile.TemporaryDirectory` it runs inside.
        """
        args = ["logs", pod_name, "-n", namespace, "-f", f"--tail={POD_LOG_TAIL_LINES}"]
        if container:
            args += ["-c", container]

        with tempfile.TemporaryDirectory() as config_dir:
            config_path = os.path.join(config_dir, "kubeconfig.yaml")
            with open(config_path, "w") as config_file:
                config_file.write(self.kubeconfig)

            env = {**os.environ, "KUBECONFIG": config_path}
            process = subprocess.Popen(
                [KUBECTL_PATH, *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                bufsize=1,
            )
            try:
                for line in process.stdout:  # type: ignore[union-attr]  # stdout=PIPE: never None
                    yield line.rstrip("\n")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

            if process.returncode not in (0, None):
                stderr = (process.stderr.read() or "").strip()  # type: ignore[union-attr]  # stderr=PIPE
                raise RuntimeError(stderr or f"kubectl logs -f exited with code {process.returncode}")

    def describe_pod(self, namespace, pod_name):
        try:
            process = self._run_kubectl(
                ["describe", "pod", pod_name, "-n", namespace], timeout=POD_LOGS_TIMEOUT_SECONDS
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not describe pod: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl describe failed.")
        return process.stdout

    def list_resources(self, kubectl_kind, namespace=None, all_namespaces=False):
        """Raw `kubectl get <kind> -o json` items — generic across any
        resource kind (namespaces, nodes, services, ingresses, pv, pvc, ...).
        Summarizing each item into display columns is left to the caller
        (see deployment_pods.routes.RESOURCE_KINDS) since that's inherently
        per-kind, not something the provider should know about.
        """
        args = ["get", kubectl_kind, "-o", "json"]
        if all_namespaces:
            args.append("--all-namespaces")
        elif namespace:
            args += ["-n", namespace]

        try:
            process = self._run_kubectl(args, timeout=POD_LIST_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not list {kubectl_kind}: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or f"kubectl get {kubectl_kind} failed.")
        return json.loads(process.stdout).get("items", [])

    def everything_running(self):
        """Every workload, pod, service and ingress on the cluster as raw
        objects, in one call. Read-only. An account that may not list
        Ingresses still gets the rest."""
        try:
            process = self._run_kubectl(
                ["get", "deployments,statefulsets,daemonsets,pods,services,ingresses", "--all-namespaces", "-o", "json",
                 f"--request-timeout={LIVE_STATUS_TIMEOUT_SECONDS}s"],
                timeout=LIVE_STATUS_TIMEOUT_SECONDS + 5,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"No answer within {LIVE_STATUS_TIMEOUT_SECONDS} seconds.") from None
        except OSError as exc:
            raise RuntimeError(f"Could not run kubectl: {exc}") from None
        if process.returncode != 0:
            problems = [line for line in process.stderr.splitlines() if line.strip()]
            if not problems or not process.stdout.strip() or any("ingresses" not in line for line in problems):
                raise RuntimeError(process.stderr.strip() or "kubectl get failed.")
        return json.loads(process.stdout).get("items", [])

    def describe_resource(self, kubectl_kind, name, namespace=None):
        args = ["describe", kubectl_kind, name]
        if namespace:
            args += ["-n", namespace]

        try:
            process = self._run_kubectl(args, timeout=POD_LOGS_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not describe {kubectl_kind}/{name}: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or f"kubectl describe {kubectl_kind} failed.")
        return process.stdout

    def create_namespace(self, name, labels=None):
        """Create (or update, via kubectl apply's upsert semantics) a
        Namespace. Reused as-is for the "edit" action too — a Namespace's
        only meaningfully-editable surface is its labels.
        """
        manifest: dict[str, Any] = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name}}
        if labels:
            manifest["metadata"]["labels"] = labels
        # JSON is valid YAML — kubectl apply -f - accepts it directly, so
        # there's no need to hand-build YAML text (risky for arbitrary
        # secret values below) or add a PyYAML dependency (same rationale as
        # resolver.py's regex-only approach — this module never parses or
        # generates real YAML anywhere).
        return self.apply(json.dumps(manifest))

    def delete_namespace(self, name):
        try:
            process = self._run_kubectl(["delete", "namespace", name, "--ignore-not-found=true"])
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(
                success=False, log=log, error=f"kubectl delete namespace exited with code {process.returncode}"
            )
        return DeployResult(success=True, log=log)

    def list_secrets(self, namespace=None):
        """[{name, namespace, type, keys, created_at}, ...] — `keys` is the
        sorted list of data key *names* only, values are never decoded or
        returned (same "write-only" boundary as DeploymentServer.kubeconfig/
        RegistryTarget.token elsewhere in this app).
        """
        args = ["get", "secrets", "-o", "json"]
        args += ["-n", namespace] if namespace else ["--all-namespaces"]

        try:
            process = self._run_kubectl(args, timeout=POD_LIST_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not list secrets: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl get secrets failed.")

        secrets = []
        for item in json.loads(process.stdout).get("items", []):
            metadata = item.get("metadata", {})
            secrets.append(
                {
                    "name": metadata.get("name"),
                    "namespace": metadata.get("namespace"),
                    "type": item.get("type"),
                    "keys": sorted((item.get("data") or {}).keys()),
                    "created_at": metadata.get("creationTimestamp"),
                }
            )
        return secrets

    def get_secret(self, namespace, name):
        """{"type": ..., "keys": [...]} for edit-form pre-fill — key names
        only, values are never decoded or returned.
        """
        try:
            process = self._run_kubectl(
                ["get", "secret", name, "-n", namespace, "-o", "json"], timeout=POD_LIST_TIMEOUT_SECONDS
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not fetch secret: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl get secret failed.")

        item = json.loads(process.stdout)
        return {"type": item.get("type"), "keys": sorted((item.get("data") or {}).keys())}

    def create_secret(self, namespace, name, data):
        """`data`: {key: plaintext_value} — sent as `stringData`, which the
        API server base64-encodes into `data` itself; this process never
        base64-encodes or otherwise touches the values.
        """
        manifest = {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": "Opaque",
            "metadata": {"name": name, "namespace": namespace},
            "stringData": data,
        }
        return self.apply(json.dumps(manifest))

    def update_secret(self, namespace, name, data_updates, removed_keys=None):
        """Merge-style update for an Opaque secret: keys in `data_updates`
        are set/overwritten (plaintext, via `stringData`), keys in
        `removed_keys` are dropped, and every other existing key is carried
        forward untouched — copied through as its still-base64-encoded value
        from the live object, never decoded. Relies on `kubectl apply`'s
        three-way merge (via its last-applied-configuration annotation) to
        actually remove a key that's absent from this new payload; a secret
        that was never previously `apply`'d by this app has no such
        annotation yet, so a stale key might not be pruned on its very first
        edit through here — standard `kubectl apply` behavior, not
        special-cased.
        """
        try:
            process = self._run_kubectl(
                ["get", "secret", name, "-n", namespace, "-o", "json"], timeout=POD_LIST_TIMEOUT_SECONDS
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not fetch secret: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl get secret failed.")

        current = json.loads(process.stdout)
        existing_data = current.get("data") or {}
        removed = set(removed_keys or [])
        kept_data = {
            key: value for key, value in existing_data.items() if key not in removed and key not in data_updates
        }

        manifest = {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": current.get("type") or "Opaque",
            "metadata": {"name": name, "namespace": namespace},
            "data": kept_data,
            "stringData": data_updates,
        }
        return self.apply(json.dumps(manifest))

    def create_image_pull_secret(self, namespace, name, registry_server, username, password, email=None):
        """A `kubernetes.io/dockerconfigjson` secret for `imagePullSecrets` —
        reused as-is for edit too (always resubmitted whole, no per-field
        merge — unlike an Opaque secret's independent keys, this is really
        one blob).
        """
        auth_entry = {
            "username": username,
            "password": password,
            "auth": base64.b64encode(f"{username}:{password}".encode()).decode(),
        }
        if email:
            auth_entry["email"] = email

        dockerconfigjson = json.dumps({"auths": {registry_server: auth_entry}})
        manifest = {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": "kubernetes.io/dockerconfigjson",
            "metadata": {"name": name, "namespace": namespace},
            "stringData": {".dockerconfigjson": dockerconfigjson},
        }
        return self.apply(json.dumps(manifest))

    def delete_secret(self, namespace, name):
        try:
            process = self._run_kubectl(["delete", "secret", name, "-n", namespace, "--ignore-not-found=true"])
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(
                success=False, log=log, error=f"kubectl delete secret exited with code {process.returncode}"
            )
        return DeployResult(success=True, log=log)

    def list_configmaps(self, namespace=None):
        """[{name, namespace, data, created_at}, ...] — unlike list_secrets,
        `data` here is the real (plaintext) key/value map, not just key
        names: ConfigMap data isn't sensitive, so there's no "write-only"
        boundary to maintain and no reason to force a second kubectl call
        later just to pre-fill an edit form with real values.
        """
        args = ["get", "configmaps", "-o", "json"]
        args += ["-n", namespace] if namespace else ["--all-namespaces"]

        try:
            process = self._run_kubectl(args, timeout=POD_LIST_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not list configmaps: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl get configmaps failed.")

        configmaps = []
        for item in json.loads(process.stdout).get("items", []):
            metadata = item.get("metadata", {})
            configmaps.append(
                {
                    "name": metadata.get("name"),
                    "namespace": metadata.get("namespace"),
                    "data": item.get("data") or {},
                    "created_at": metadata.get("creationTimestamp"),
                }
            )
        return configmaps

    def create_configmap(self, namespace, name, data):
        """`data`: {key: plaintext_value}. Reused as-is for edit too (apply
        is upsert, and — unlike an Opaque Secret's blank-to-keep dance —
        there's nothing to hide here, so the edit form just resubmits the
        full current key/value set with the user's changes applied).
        """
        manifest = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": namespace},
            "data": data,
        }
        return self.apply(json.dumps(manifest))

    def delete_configmap(self, namespace, name):
        try:
            process = self._run_kubectl(["delete", "configmap", name, "-n", namespace, "--ignore-not-found=true"])
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(
                success=False, log=log, error=f"kubectl delete configmap exited with code {process.returncode}"
            )
        return DeployResult(success=True, log=log)

    def list_ingresses(self, namespace=None):
        """[{name, namespace, hosts, rule_count, tls_secret_names,
        ingress_class_name, spec, created_at}, ...] — like list_configmaps,
        `spec` here is the real, full rule/backend/TLS structure (Ingress
        data isn't sensitive), used both for the summary table and to
        pre-fill the edit form (Form or raw-YAML mode) in one call, no
        separate per-row kubectl round-trip needed.
        """
        args = ["get", "ingress", "-o", "json"]
        args += ["-n", namespace] if namespace else ["--all-namespaces"]

        try:
            process = self._run_kubectl(args, timeout=POD_LIST_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not list ingresses: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl get ingress failed.")

        ingresses = []
        for item in json.loads(process.stdout).get("items", []):
            metadata = item.get("metadata", {})
            spec = item.get("spec", {}) or {}
            rules = spec.get("rules", []) or []
            ingresses.append(
                {
                    "name": metadata.get("name"),
                    "namespace": metadata.get("namespace"),
                    "created_at": metadata.get("creationTimestamp"),
                    "hosts": [rule.get("host") or "*" for rule in rules],
                    "rule_count": len(rules),
                    "tls_secret_names": [
                        tls.get("secretName") for tls in (spec.get("tls") or []) if tls.get("secretName")
                    ],
                    "ingress_class_name": spec.get("ingressClassName"),
                    "spec": spec,
                }
            )
        return ingresses

    def delete_ingress(self, namespace, name):
        try:
            process = self._run_kubectl(["delete", "ingress", name, "-n", namespace, "--ignore-not-found=true"])
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(
                success=False, log=log, error=f"kubectl delete ingress exited with code {process.returncode}"
            )
        return DeployResult(success=True, log=log)

    def list_network_policies(self, namespace=None):
        """[{name, namespace, pod_selector, policy_types, ingress_rule_count,
        egress_rule_count, spec, annotations, created_at}, ...] — same
        one-call-powers-list-and-edit-prefill shape as list_ingresses.
        """
        args = ["get", "networkpolicies", "-o", "json"]
        args += ["-n", namespace] if namespace else ["--all-namespaces"]

        try:
            process = self._run_kubectl(args, timeout=POD_LIST_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not list network policies: {exc}") from None
        if process.returncode != 0:
            raise RuntimeError(process.stderr.strip() or "kubectl get networkpolicies failed.")

        policies = []
        for item in json.loads(process.stdout).get("items", []):
            metadata = item.get("metadata", {})
            spec = item.get("spec", {}) or {}
            policies.append(
                {
                    "name": metadata.get("name"),
                    "namespace": metadata.get("namespace"),
                    "created_at": metadata.get("creationTimestamp"),
                    "pod_selector": (spec.get("podSelector") or {}).get("matchLabels") or {},
                    "policy_types": spec.get("policyTypes") or [],
                    "ingress_rule_count": len(spec.get("ingress") or []),
                    "egress_rule_count": len(spec.get("egress") or []),
                    "spec": spec,
                    "annotations": metadata.get("annotations") or {},
                }
            )
        return policies

    def delete_network_policy(self, namespace, name):
        try:
            process = self._run_kubectl(
                ["delete", "networkpolicy", name, "-n", namespace, "--ignore-not-found=true"]
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(
                success=False, log=log, error=f"kubectl delete networkpolicy exited with code {process.returncode}"
            )
        return DeployResult(success=True, log=log)

    # --- Helm releases (DeploymentManifest.source_type == "helm") ---

    def helm_upgrade(self, chart, release, namespace, values_yaml):
        """`helm upgrade --install`, without waiting for the pods (a
        workflow's check step does that), so a release whose pods don't
        come up stays installed rather than being rolled back."""
        try:
            with helm_session(self.kubeconfig) as (run, home):
                ref = prepare_chart(run, chart, home)
                values_path = os.path.join(home, "values.yaml")
                with open(values_path, "w") as values_file:
                    values_file.write(values_yaml or "")
                args = [
                    "upgrade", "--install", release, ref,
                    "--namespace", namespace, "--create-namespace",
                    "-f", values_path,
                ]
                if chart.archive is None:  # an uploaded archive is already one exact version
                    args += ["--version", chart.version]
                process = run(args, timeout=APPLY_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired, HelmError) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(success=False, log=log, error=f"helm upgrade exited with code {process.returncode}")
        return DeployResult(success=True, log=log)

    def helm_uninstall(self, release, namespace):
        try:
            with helm_session(self.kubeconfig) as (run, _home):
                # --ignore-not-found: same reasoning as delete() — already gone is the goal.
                process = run(["uninstall", release, "--namespace", namespace, "--ignore-not-found"],
                              timeout=APPLY_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(success=False, log=log, error=f"helm uninstall exited with code {process.returncode}")
        return DeployResult(success=True, log=log)

    def helm_live_status(self, release, namespace):
        try:
            with helm_session(self.kubeconfig) as (run, _home):
                process = run(["status", release, "--namespace", namespace, "-o", "json"],
                              timeout=LIVE_STATUS_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not check Helm release status: {exc}") from None

        if process.returncode == 0:
            return live_status_from_json(process.stdout)
        if "not found" in process.stderr.lower():
            return "missing"
        raise RuntimeError(process.stderr.strip() or "helm status failed.")

    def helm_release_info(self, release, namespace):
        """None if the release isn't installed, else {"status": "deployed"|...,
        "chart_version": "1.2.3" or "" if it can't be read, "values": {the
        values it was installed with}}. Read-only.

        Only uses commands Helm 3 and 4 share: `helm status` (the same call
        helm_live_status makes every poll) and `helm get values`. `helm list`
        is avoided: its flags differ between versions (Helm 4 has no --all)."""
        try:
            with helm_session(self.kubeconfig) as (run, _home):
                status = run(["status", release, "--namespace", namespace, "-o", "json"],
                             timeout=LIVE_STATUS_TIMEOUT_SECONDS)
                if status.returncode != 0:
                    if "not found" in status.stderr.lower():
                        return None
                    raise RuntimeError(status.stderr.strip() or "helm status failed.")
                release_json = json.loads(status.stdout or "{}")
                chart_version = str(((release_json.get("chart") or {}).get("metadata") or {}).get("version") or "")
                if not chart_version:
                    # Not in every version's status output; `helm get metadata` has it.
                    metadata = run(["get", "metadata", release, "--namespace", namespace, "-o", "json"],
                                   timeout=LIVE_STATUS_TIMEOUT_SECONDS)
                    if metadata.returncode == 0:
                        chart_version = str(json.loads(metadata.stdout or "{}").get("version") or "")
                values = run(["get", "values", release, "--namespace", namespace, "-o", "json"],
                             timeout=LIVE_STATUS_TIMEOUT_SECONDS)
                if values.returncode != 0:
                    raise RuntimeError(values.stderr.strip() or "helm get values failed.")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not read Helm release: {exc}") from None
        except ValueError:
            raise RuntimeError("Helm's answer couldn't be read.") from None
        return {
            "status": (release_json.get("info") or {}).get("status") or "unknown",
            "chart_version": chart_version,
            "values": json.loads(values.stdout or "null") or {},
        }

    def helm_release_manifest(self, release, namespace):
        """The release's rendered Kubernetes YAML (`helm get manifest`), or
        None when there's no such release. Read-only."""
        try:
            with helm_session(self.kubeconfig) as (run, _home):
                process = run(["get", "manifest", release, "--namespace", namespace],
                              timeout=LIVE_STATUS_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Could not read the Helm release: {exc}") from None
        if process.returncode == 0:
            return process.stdout
        if "not found" in process.stderr.lower():
            return None
        raise RuntimeError(process.stderr.strip() or "helm get manifest failed.")

    def helm_restart(self, release, namespace):
        """A rolling restart of the release's Deployments/StatefulSets/
        DaemonSets (no downtime), unlike restart()'s delete+apply — Helm
        keeps owning every resource, nothing is torn down. Config changes
        go through Deploy/Update (helm upgrade), not this."""
        try:
            with helm_session(self.kubeconfig) as (run, _home):
                process = run(["get", "manifest", release, "--namespace", namespace])
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))
        if process.returncode != 0:
            return DeployResult(success=False, log=process.stderr,
                                error=f"helm get manifest exited with code {process.returncode}")

        release_manifest = process.stdout
        targets = self._rollout_targets(release_manifest, default_namespace=namespace)
        if not targets:
            return DeployResult(success=True, log="Release has no Deployment/StatefulSet/DaemonSet to restart.\n")

        log_parts: list[str] = []
        for kind, name, target_namespace, _labels in targets:
            try:
                restart = self._run_kubectl(["rollout", "restart", f"{kind.lower()}/{name}", "-n", target_namespace])
            except (OSError, subprocess.TimeoutExpired) as exc:
                return DeployResult(success=False, log="".join(log_parts), error=str(exc))
            log_parts.append(restart.stdout + restart.stderr)
            if restart.returncode != 0:
                return DeployResult(success=False, log="".join(log_parts),
                                    error=f"kubectl rollout restart {kind.lower()}/{name} failed")

        return DeployResult(success=True, log="".join(log_parts))

    def restart_deployment(self, namespace, name):
        """A true `kubectl rollout restart` against one specific, already-
        named Deployment object — the zero-downtime rolling recycle that
        `restart()` above deliberately does NOT do anymore (see that
        method's docstring). Only meaningful for a resource kind rollout
        restart actually understands, which is exactly why this takes a
        concrete Deployment name/namespace instead of arbitrary manifest
        YAML — no kind-guessing involved.
        """
        try:
            process = self._run_kubectl(["rollout", "restart", f"deployment/{name}", "-n", namespace])
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeployResult(success=False, log="", error=str(exc))

        log = process.stdout + process.stderr
        if process.returncode != 0:
            return DeployResult(
                success=False, log=log, error=f"kubectl rollout restart exited with code {process.returncode}"
            )
        return DeployResult(success=True, log=log)

    def find_deployments_using_secret(self, namespace, secret_name):
        """Names of Deployments in `namespace` whose pod template references
        Secret `secret_name` — via a container/initContainer's `env[].
        valueFrom.secretKeyRef`, `envFrom[].secretRef`, or a `volumes[].
        secret.secretName`. An already-running Pod never picks up an
        updated Secret's value on its own (env vars and imagePullSecrets are
        injected once, at container start), so the caller uses this to know
        which Deployments actually need a rollout restart after a Secret
        edit — restarting every Deployment in the namespace regardless of
        whether it even references the secret would be needless churn.
        """
        deployments = self.list_resources("deployment", namespace=namespace, all_namespaces=False)
        names = []
        for item in deployments:
            pod_spec = (item.get("spec") or {}).get("template", {}).get("spec", {}) or {}
            if self._pod_spec_references_secret(pod_spec, secret_name):
                name = item.get("metadata", {}).get("name")
                if name:
                    names.append(name)
        return sorted(names)

    @staticmethod
    def _pod_spec_references_secret(pod_spec, secret_name):
        containers = (pod_spec.get("containers") or []) + (pod_spec.get("initContainers") or [])
        for container in containers:
            for env_var in container.get("env") or []:
                secret_ref = (env_var.get("valueFrom") or {}).get("secretKeyRef") or {}
                if secret_ref.get("name") == secret_name:
                    return True
            for env_from in container.get("envFrom") or []:
                secret_ref = env_from.get("secretRef") or {}
                if secret_ref.get("name") == secret_name:
                    return True
        for volume in pod_spec.get("volumes") or []:
            secret_volume = volume.get("secret") or {}
            if secret_volume.get("secretName") == secret_name:
                return True
        return False
