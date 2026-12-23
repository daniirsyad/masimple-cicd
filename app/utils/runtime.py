import os
import sys
import threading
import time

# Set by worker.py: the standalone worker process is never a reloader parent,
# even with app.debug on and no gunicorn.
WORKER_PROCESS = False


def is_werkzeug_reloader_parent(app):
    """True only for Werkzeug's own dev-server reloader *parent* process —
    the one that watches for file changes and re-execs a child rather than
    ever serving a real request itself (the child gets WERKZEUG_RUN_MAIN=true
    set on it; the parent never does). Background worker threads (build,
    deploy, workflow — see their start_worker()s) must not start in that
    parent, since it's about to be killed/replaced and would otherwise leave
    a second, orphaned poller running.

    `app.debug` alone is NOT enough to detect this — it's just a Flask config
    value with no bearing on which WSGI server is running the app. Under
    gunicorn (this app's actual deployment target), app.debug can easily be
    True too (e.g. FLASK_ENV=development in .env), but there is no reloader
    and no doomed parent process, so the threads must start for real. Since
    gunicorn always imports its own `gunicorn` package into the process
    that's actually serving requests, checking for it rules out gunicorn
    workers being mistaken for a Werkzeug reloader parent.
    """
    return not WORKER_PROCESS and app.debug and "gunicorn" not in sys.modules and os.environ.get("WERKZEUG_RUN_MAIN") != "true"


RESTART_DELAY_SECONDS = 5


def keep_running(app, loop):
    """Runs a background loop for the life of the process, starting it again
    if it crashes. The loops handle their own errors by writing to the
    database (log_error, a job's final status), so while Postgres is down
    that raises too and would end the thread for good, with the process still
    looking healthy. Reported on stderr, the one place that always works.
    """
    while True:
        try:
            loop(app)
            return
        except Exception as exc:
            reason = (str(exc).strip() or "no message").splitlines()[0]
            app.logger.error(
                "%s stopped, restarting in %ss: %s: %s",
                threading.current_thread().name, RESTART_DELAY_SECONDS, type(exc).__name__, reason,
            )
        time.sleep(RESTART_DELAY_SECONDS)


def start_worker_thread(app, loop, name):
    """Every long-running background thread starts here, never with a bare
    threading.Thread. `loop` is called with the app, possibly more than once."""
    threading.Thread(target=keep_running, args=(app, loop), daemon=True, name=name).start()
