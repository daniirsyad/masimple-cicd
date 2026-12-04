"""Pod checks: are a manifest's pods actually running on its servers?

Read-only and separate from deploys. The live-status poller only knows
whether the objects exist; this reads each Deployment/StatefulSet/DaemonSet
of what is currently deployed (the deployed execution's rendered YAML, or
the Helm release's manifest) and checks its pods are updated and ready.

A check is queued as a PodCheck with one PodCheckResult per manifest and
server, and run by this module's worker, never inside a request or the
workflow orchestrator's tick (a slow cluster would hold those up). Checks
run in their own threads, so one waiting several minutes doesn't hold up
the others.
"""
import threading
import time
from datetime import datetime, timedelta

from app.extensions import db
from app.models import PodCheck, PodCheckResult
from app.services.deployment.helpers import provider_for_server
from app.services.deployment.worker import get_current_deployment
from app.utils.error_logger import log_error
from app.utils.runtime import is_werkzeug_reloader_parent

POLL_INTERVAL_SECONDS = 2
# How often a waiting check re-reads the pods that weren't ready yet.
RECHECK_INTERVAL_SECONDS = 5
# Checks running at once in one process; more wait in the queue.
MAX_CONCURRENT_CHECKS = 4
# A check still "running" this long after its wait ran out was cut off
# (the worker restarted); it's failed so a workflow waiting on it moves on.
STALE_AFTER_WAIT_SECONDS = 10 * 60

# How long a check may wait for pods to become ready: the choices offered by
# the "Check pods" dialog and a workflow check step. 0 = check once.
WAIT_CHOICES = [(0, "Check once"), (60, "Up to 1 minute"), (300, "Up to 5 minutes"), (600, "Up to 10 minutes")]

_worker_started = False
_worker_lock = threading.Lock()


def enqueue_pod_check(manifests, triggered_by, wait_seconds=0):
    """Queues a check of every manifest on each of its target servers.
    `triggered_by` is a user id (or None). A selection with no target
    servers at all fails straight away, so a workflow step doesn't wait."""
    check = PodCheck(wait_seconds=max(int(wait_seconds or 0), 0), triggered_by=triggered_by, status="queued")
    db.session.add(check)
    db.session.flush()
    count = 0
    for manifest in manifests:
        for server in manifest.target_servers:
            db.session.add(
                PodCheckResult(
                    check_id=check.id,
                    manifest_id=manifest.id,
                    server_id=server.id,
                    manifest_name=manifest.name,
                    server_name=server.name,
                )
            )
            count += 1
    if count == 0:
        check.status = "failed"
        check.error = "None of these manifests has a target server."
        check.finished_at = datetime.utcnow()
    db.session.commit()
    return check


def check_pair(result):
    """(status, message, workloads, retry) for one manifest on one server,
    right now. `retry` = it may still become ready, so a waiting check reads
    it again; a missing deploy, an error or a crash-looping pod won't."""
    if result.manifest_id is None or result.server_id is None:
        return "failed", "Its manifest or server was deleted.", [], False
    execution = get_current_deployment(result.manifest_id, result.server_id)
    if execution is None or execution.run.action == "stop":
        return "failed", "Not deployed here.", [], False

    try:
        provider = provider_for_server(result.server)
        if execution.helm_release_name:
            release_yaml = provider.helm_release_manifest(execution.helm_release_name, execution.helm_namespace)
            if release_yaml is None:
                return "failed", f"Helm release {execution.helm_release_name} isn't on the cluster.", [], False
            workloads = provider.check_workloads(release_yaml, namespace=execution.helm_namespace)
        else:
            workloads = provider.check_workloads(execution.rendered_yaml or "")
    except NotImplementedError as exc:
        return "failed", str(exc), [], False
    except Exception as exc:
        return "failed", f"Couldn't check: {exc}", [], False

    if not workloads:
        return "success", "Nothing to run: no Deployment, StatefulSet or DaemonSet in it.", [], False
    not_ready = [w for w in workloads if not w["ok"]]
    if not not_ready:
        noun = "workload" if len(workloads) == 1 else "workloads"
        return "success", f"{len(workloads)} of {len(workloads)} {noun} ready.", workloads, False
    problems = "; ".join(
        f"{w['kind']} {w['name']}: {w['reason']}" + (f" ({w['pod_problem']})" if w.get("pod_problem") else "")
        for w in not_ready
    )
    retry = not any(w.get("pod_problem") for w in not_ready)
    return "failed", problems, workloads, retry


def run_pod_check(check_id):
    """Checks every pair; while `wait_seconds` lasts, re-checks the ones
    that may still become ready. Then settles the check's status."""
    check = PodCheck.query.get(check_id)
    deadline = time.monotonic() + check.wait_seconds
    pending = check.results.all()
    while pending:
        can_wait = time.monotonic() + RECHECK_INTERVAL_SECONDS <= deadline
        again = []
        for result in pending:
            status, message, workloads, retry = check_pair(result)
            result.message, result.workloads = message, workloads
            result.checked_at = datetime.utcnow()
            if retry and can_wait:
                # Still waiting: stays "queued" (shown as in progress) with
                # its latest state as the message.
                result.status = "queued"
                again.append(result)
            else:
                result.status = status
        db.session.commit()
        if not again:
            break
        time.sleep(RECHECK_INTERVAL_SECONDS)
        pending = again

    check.status = "success" if all(r.status == "success" for r in check.results) else "failed"
    check.finished_at = datetime.utcnow()
    db.session.commit()


def fail_stale_checks():
    now = datetime.utcnow()
    for check in PodCheck.query.filter_by(status="running").with_for_update(skip_locked=True):
        cutoff = check.started_at + timedelta(seconds=check.wait_seconds + STALE_AFTER_WAIT_SECONDS)
        if now < cutoff:
            continue
        check.status = "failed"
        check.error = "The check was cut off (the worker restarted). Run it again."
        check.finished_at = now
        check.results.filter_by(status="queued").update({"status": "failed", "message": check.error})
    db.session.commit()


def _claim_next_check():
    check = (
        PodCheck.query.filter_by(status="queued")
        .order_by(PodCheck.created_at)
        .with_for_update(skip_locked=True)
        .first()
    )
    if check is None:
        db.session.rollback()
        return None
    check.status = "running"
    check.started_at = datetime.utcnow()
    db.session.commit()
    return check.id


def _run_in_thread(app, check_id, slots):
    try:
        with app.app_context():
            try:
                run_pod_check(check_id)
            except Exception as exc:
                db.session.rollback()
                check = db.session.get(PodCheck, check_id)
                if check is not None:
                    check.status = "failed"
                    check.error = f"The check failed: {exc}"
                    check.finished_at = datetime.utcnow()
                    db.session.commit()
                log_error(source="deployment.pod_check", exc=exc, description=f"Pod check {check_id} failed: {exc}")
            finally:
                db.session.remove()
    finally:
        slots.release()


def _poll_loop(app):
    slots = threading.BoundedSemaphore(MAX_CONCURRENT_CHECKS)
    while True:
        claimed = None
        if slots.acquire(blocking=False):
            try:
                with app.app_context():
                    fail_stale_checks()
                    claimed = _claim_next_check()
                    db.session.remove()
            except Exception as exc:
                with app.app_context():
                    db.session.rollback()
                    db.session.remove()
                    log_error(source="deployment.pod_check.poll_loop", exc=exc,
                              description=f"Pod check poll loop iteration failed: {exc}")
            if claimed is None:
                slots.release()
            else:
                threading.Thread(
                    target=_run_in_thread, args=(app, claimed, slots), daemon=True, name="pod-check"
                ).start()
                continue
        time.sleep(POLL_INTERVAL_SECONDS)


def start_worker(app):
    """Start this process's pod-check worker thread, once. Same TESTING and
    Werkzeug-reloader guards as the deploy worker."""
    global _worker_started
    if app.config.get("TESTING") or is_werkzeug_reloader_parent(app):
        return
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True
    threading.Thread(target=_poll_loop, args=(app,), daemon=True, name="pod-check-worker").start()
