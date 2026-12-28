"""The Deployment Map's facts: which apps are deployed on which server (from
the database) and how their pods are doing right now (from the cluster).

A cluster is read with one kubectl call for everything on it, and the answer
is shared for a few seconds between everyone looking at the map.
"""
import re
import threading
import time
from dataclasses import dataclass, field

import yaml
from sqlalchemy.orm import undefer

from app.models import DeploymentExecution
from app.services.deployment.helpers import KUBE_CONNECTION_TYPE, provider_for_server
from app.services.deployment.kubernetes_provider import (
    FAIL_FAST_WAITING_REASONS,
    WORKLOAD_KINDS,
    workload_readiness,
)
from app.services.deployment.resolver import short_version, split_image_ref

READ_TTL_SECONDS = 3
# A cluster that didn't answer isn't asked again for this long: each try holds
# a web thread until it times out.
FAILED_TTL_SECONDS = 30
SHAPES_KEPT = 500
# The cluster's own parts, not apps someone forgot about.
SYSTEM_NAMESPACES = {"kube-system", "kube-public", "kube-node-lease"}
HOST_PATTERN = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", re.I)

WAITING_WORDS = {
    "CrashLoopBackOff": "keeps crashing",
    "ImagePullBackOff": "can't pull its image",
    "ErrImagePull": "can't pull its image",
    "InvalidImageName": "has an invalid image name",
    "CreateContainerConfigError": "is missing a secret or configmap it needs",
}


@dataclass
class Shape:
    """What one execution put on the cluster: never changes, so it's kept."""
    namespace: str
    workloads: list = field(default_factory=list)  # (kind, name, namespace or None)


_shapes: dict = {}


def _shape_from_yaml(text, namespace=None):
    shape = Shape(namespace or "")
    try:
        for doc in yaml.load_all(text or "", Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
            if not isinstance(doc, dict):
                continue
            metadata = doc.get("metadata") or {}
            own = metadata.get("namespace") or namespace
            if doc.get("kind") in WORKLOAD_KINDS and metadata.get("name"):
                if not shape.workloads:
                    shape.namespace = own or shape.namespace
                shape.workloads.append((doc["kind"], metadata["name"], own))
            shape.namespace = shape.namespace or own or ""
    except yaml.YAMLError:
        pass
    shape.namespace = shape.namespace or "default"
    return shape


def _remember(execution_id, shape):
    if len(_shapes) >= SHAPES_KEPT:
        _shapes.clear()
    _shapes[execution_id] = shape
    return shape


def shapes_for(executions):
    """{execution id: Shape} without asking a cluster. A Helm release's
    workloads are only known once its cluster has been read."""
    unknown = [e.id for e in executions if e.id not in _shapes and not e.helm_release_name]
    if unknown:
        for execution in DeploymentExecution.query.options(undefer(DeploymentExecution.rendered_yaml)).filter(
            DeploymentExecution.id.in_(unknown)
        ):
            _remember(execution.id, _shape_from_yaml(execution.rendered_yaml))
    return {e.id: _shapes.get(e.id) or Shape(e.helm_namespace or "default") for e in executions}


def _pod(item):
    """One pod for the map, or None for one that has finished or is going away."""
    metadata, status = item.get("metadata") or {}, item.get("status") or {}
    if metadata.get("deletionTimestamp") or status.get("phase") in ("Succeeded", "Failed"):
        return None
    containers = status.get("containerStatuses") or []
    restarts = sum(c.get("restartCount") or 0 for c in containers)
    state, why = "starting", ""
    for container in [*(status.get("initContainerStatuses") or []), *containers]:
        reason = ((container.get("state") or {}).get("waiting") or {}).get("reason")
        if reason in FAIL_FAST_WAITING_REASONS:
            state, why = "failing", WAITING_WORDS.get(reason, f"is stuck: {reason}")
            ended = (container.get("lastState") or {}).get("terminated") or {}
            if ended.get("reason") == "OOMKilled":
                why = "keeps running out of memory"
            break
    if state == "starting" and containers and all(c.get("ready") for c in containers):
        state = "ready"
    return {"name": metadata.get("name"), "state": state, "why": why, "restarts": restarts}


def _matches(selector, labels):
    return bool(selector) and all(labels.get(key) == value for key, value in selector.items())


def _addresses(items, labels):
    """The Ingress addresses that lead to pods with these labels, in one namespace's items."""
    services = {
        item["metadata"]["name"]
        for item in items
        if item.get("kind") == "Service" and _matches((item.get("spec") or {}).get("selector"), labels)
    }
    urls = []
    for item in items:
        if item.get("kind") != "Ingress":
            continue
        spec = item.get("spec") or {}
        secure = {host for tls in spec.get("tls") or [] for host in tls.get("hosts") or []}
        for rule in spec.get("rules") or []:
            host = rule.get("host") or ""
            for path in (rule.get("http") or {}).get("paths") or []:
                service = ((path.get("backend") or {}).get("service") or {}).get("name")
                if service in services and HOST_PATTERN.fullmatch(host):
                    urls.append(f"{'https' if host in secure else 'http'}://{host}")
    return urls


def _describe(shape, by_namespace, by_name):
    workloads, urls = [], []
    for kind, name, namespace in shape.workloads:
        found = by_name.get((kind, namespace or "default", name))
        ready, desired, ok, reason = workload_readiness(kind, found)
        pods = []
        if found is not None:
            spec = found.get("spec") or {}
            items = by_namespace[found["metadata"].get("namespace")]
            selector = (spec.get("selector") or {}).get("matchLabels") or {}
            for item in items:
                if item.get("kind") == "Pod" and _matches(selector, item["metadata"].get("labels") or {}):
                    pod = _pod(item)
                    if pod:
                        pods.append(pod)
            urls += _addresses(items, ((spec.get("template") or {}).get("metadata") or {}).get("labels") or {})
        pods.sort(key=lambda pod: pod["name"])
        failing = next((pod for pod in pods if pod["state"] == "failing"), None)
        workloads.append({
            "name": name, "ready": ready, "desired": desired, "ok": ok, "pods": pods,
            # Something that won't fix itself; just "not ready yet" isn't.
            "trouble": f"{name} {failing['why']}" if failing else f"{name} is {reason}" if desired == 0 else "",
        })
    return {"namespace": shape.namespace, "workloads": workloads, "urls": list(dict.fromkeys(urls))}


def _others(items, by_namespace, by_name, ours):
    """The apps on the cluster that no manifest here has deployed (`ours`: the
    workloads that one has). What a Helm chart installed together is one app."""
    groups: dict = {}
    for item in items:
        metadata = item["metadata"]
        namespace, name = metadata.get("namespace"), metadata.get("name")
        if item.get("kind") not in WORKLOAD_KINDS or namespace in SYSTEM_NAMESPACES:
            continue
        if (item["kind"], namespace, name) not in ours:
            app = (metadata.get("labels") or {}).get("app.kubernetes.io/instance") or name
            groups.setdefault((namespace, app), []).append(item)
    others = []
    for (namespace, app), found in sorted(groups.items()):
        shape = Shape(namespace, [(item["kind"], item["metadata"]["name"], namespace) for item in found])
        images = {
            container.get("image") or ""
            for item in found
            for container in (((item.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or []
        }
        versions = {short_version(image) for image in images if "@" not in image and split_image_ref(image)[1]}
        others.append({
            "name": app, "version": versions.pop() if len(versions) == 1 else "",
            **_describe(shape, by_namespace, by_name),
        })
    return others


_reads: dict = {}  # server id -> (when it goes stale, answer)
_reading: set = set()
_lock = threading.Lock()


def read_cluster(server, executions):
    """{"apps": {manifest id: ...}, "others": [apps not deployed from here],
    "error": None or why it couldn't be read ("others" is then left out)}.

    None when someone else is reading this cluster and there's no earlier
    answer yet: ask again shortly, rather than hold a second web thread.
    """
    with _lock:
        stale_at, answer = _reads.get(server.id, (0, None))
        if time.monotonic() < stale_at or server.id in _reading:
            return answer
        _reading.add(server.id)
    answer = {"apps": {}, "error": "Its connection type can't report pods."}
    try:
        if server.connection_type == KUBE_CONNECTION_TYPE:
            answer = _read(provider_for_server(server), executions)
    except Exception as exc:
        # Shown on the map; the live-status poller already logs an unreachable cluster.
        answer = {"apps": {}, "error": (str(exc).strip().splitlines() or ["No reason given."])[-1][:200]}
    finally:
        with _lock:
            _reading.discard(server.id)
            keep = FAILED_TTL_SECONDS if answer["error"] else READ_TTL_SECONDS
            _reads[server.id] = (time.monotonic() + keep, answer)
    return answer


def _read(provider, executions):
    shapes = shapes_for(executions)
    items = provider.everything_running()
    by_name = {(i.get("kind"), i["metadata"].get("namespace"), i["metadata"].get("name")): i for i in items}
    by_namespace: dict = {}
    for item in items:
        by_namespace.setdefault(item["metadata"].get("namespace"), []).append(item)
    apps = {}
    ours: set = set()
    for execution in executions:
        shape = shapes[execution.id]
        if execution.helm_release_name and execution.id not in _shapes:
            text = provider.helm_release_manifest(execution.helm_release_name, execution.helm_namespace)
            if text is None:
                apps[str(execution.manifest_id)] = {
                    "namespace": shape.namespace, "urls": [],
                    "workloads": [{
                        "name": execution.helm_release_name, "ready": 0, "desired": 0, "ok": False, "pods": [],
                        "trouble": f"Helm release {execution.helm_release_name} isn't on the cluster",
                    }],
                }
                continue
            shape = _remember(execution.id, _shape_from_yaml(text, execution.helm_namespace))
        apps[str(execution.manifest_id)] = _describe(shape, by_namespace, by_name)
        ours.update((kind, namespace or "default", name) for kind, name, namespace in shape.workloads)
    return {"apps": apps, "others": _others(items, by_namespace, by_name, ours), "error": None}
