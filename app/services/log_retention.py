"""Deletes Activity and Error Log rows older than the retention periods set
on the Configuration page's Logs tab. Runs once an hour in one process
app-wide (advisory lock 917_442_104, app/utils/leader.py). An empty period
keeps that log forever."""
import threading
import time
from datetime import datetime, timedelta

from app.extensions import db
from app.models import ActivityLog, ErrorLog
from app.utils.error_logger import log_error
from app.utils.leader import become_leader
from app.utils.runtime import is_werkzeug_reloader_parent
from app.utils.system_config import get_system_config

PURGE_INTERVAL_SECONDS = 3600
LOG_RETENTION_LEADER_LOCK_KEY = 917_442_104

_started = False
_lock = threading.Lock()


def purge_old_logs(now=None):
    """Deletes rows past their log's retention period; returns
    {"activity": n, "error": n}. Writes one Activity Log row when it
    deleted anything, so the cleanup itself is on record."""
    now = now or datetime.utcnow()
    config = get_system_config()
    deleted = {"activity": 0, "error": 0}
    for key, model, days in (
        ("activity", ActivityLog, config.activity_log_retention_days),
        ("error", ErrorLog, config.error_log_retention_days),
    ):
        if days:
            deleted[key] = model.query.filter(model.created_at < now - timedelta(days=days)).delete(
                synchronize_session=False
            )
    if deleted["activity"] or deleted["error"]:
        db.session.add(
            ActivityLog(
                action="PURGE_OLD_LOGS",
                target_type="system_config",
                description=(
                    f"Deleted {deleted['activity']} activity log(s) older than "
                    f"{config.activity_log_retention_days or '-'} days and {deleted['error']} error log(s) older "
                    f"than {config.error_log_retention_days or '-'} days (log retention)"
                ),
            )
        )
    db.session.commit()
    return deleted


def _loop(app):
    become_leader(app, LOG_RETENTION_LEADER_LOCK_KEY)
    while True:
        with app.app_context():
            try:
                purge_old_logs()
            except Exception as exc:
                db.session.rollback()
                log_error(source="log_retention", exc=exc, description="Deleting old logs failed.")
            finally:
                db.session.remove()
        time.sleep(PURGE_INTERVAL_SECONDS)


def start_log_retention(app):
    """Start this process's hourly cleanup thread, once (same TESTING and
    reloader guards as the other workers)."""
    global _started
    if app.config.get("TESTING") or is_werkzeug_reloader_parent(app):
        return
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, args=(app,), daemon=True, name="log-retention").start()
