import os
import time
import uuid
from datetime import timedelta

from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    g,
    got_request_exception,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user
from sqlalchemy import event
from werkzeug.exceptions import Forbidden
from werkzeug.middleware.proxy_fix import ProxyFix

load_dotenv()

from app.extensions import csrf, db, login_manager, migrate  # noqa: E402
from app.utils.crypto import CredentialEncryptionError  # noqa: E402
from app.utils.error_logger import log_error  # noqa: E402
from app.utils.menu_builder import menu_builder  # noqa: E402
from app.utils.request_cache import per_request  # noqa: E402
from app.utils.setup_status import is_setup_complete  # noqa: E402
from app.utils.status_words import DEPLOY_ACTION_WORDS, status_word  # noqa: E402
from app.utils.system_config import get_system_config  # noqa: E402
from app.utils.timezone import format_local, time_ago  # noqa: E402
from config import config  # noqa: E402  must load after dotenv so env vars are set


def create_app(config_name=None):
    """Application factory."""
    config_name = config_name or os.environ.get("FLASK_ENV", "default")

    app = Flask(__name__)
    app.config.from_object(config[config_name])
    # Menu URLs are stored without the trailing slash (/deployment-servers)
    # while blueprint index routes have one; strict slashes answered every
    # sidebar click with a 308 first, one extra round trip. Set before any
    # route is registered: each rule takes this when it's added.
    app.url_map.strict_slashes = False

    proxies = app.config.get("TRUSTED_PROXY_COUNT", 0)
    if proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies, x_host=proxies)

    db.init_app(app)
    with app.app_context():
        # Counts each request's SQL queries for the Server-Timing header.
        @event.listens_for(db.engine, "before_cursor_execute")
        def _count_query(*_args):
            if has_request_context() and "query_count" in g:
                g.query_count += 1
    migrate.init_app(app, db)
    csrf.init_app(app)

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message_category = "info"

    from app import models  # noqa: F401  ensure models are registered for migrations

    @login_manager.user_loader
    def load_user(user_id):
        try:
            return models.User.query.get(uuid.UUID(user_id))
        except Exception:
            # A stale session cookie combined with a DB that's since lost its
            # users table (e.g. mid-/setup, see app/utils/setup_status.py)
            # would otherwise raise here and leave db.session's transaction
            # aborted for the rest of the request. Roll back and treat the
            # request as anonymous instead — Flask-Login already handles
            # user_loader returning None as "not logged in".
            db.session.rollback()
            return None

    @app.context_processor
    def inject_menus():
        # Pre-setup, menus/system_config tables may not even exist yet — the
        # setup wizard's own template doesn't use these, but Flask calls
        # every context processor on every render regardless, so this still
        # needs to short-circuit rather than let the query raise.
        if not app.testing and not per_request("setup_complete", is_setup_complete):
            return {"sidebar_menu": [], "navbar_menu": [], "system_config": None, "awaiting_review_count": 0}
        context = menu_builder(current_user)
        context["system_config"] = get_system_config()
        # Imported here, not at module top, to match this app's existing
        # pattern of deferring app.services imports into create_app() (see
        # e.g. start_workflow_worker below) rather than risking a circular
        # import at module load time.
        from app.services.workflow.worker import awaiting_review_step_runs_for

        context["awaiting_review_count"] = per_request(
            "awaiting_review_count", lambda: len(awaiting_review_step_runs_for(current_user))
        )
        return context

    app.jinja_env.filters["localtime"] = format_local
    app.jinja_env.filters["timeago"] = time_ago
    app.jinja_env.filters["status_word"] = status_word
    app.jinja_env.globals["DEPLOY_ACTION_WORDS"] = DEPLOY_ACTION_WORDS
    from app.services.deployment.pod_check import WAIT_CHOICES as POD_CHECK_WAIT_CHOICES

    app.jinja_env.globals["POD_CHECK_WAIT_CHOICES"] = POD_CHECK_WAIT_CHOICES

    @app.before_request
    def _start_request():
        # Registered first, so it runs before every other hook. See
        # app/utils/request_cache.py for why the cache needs emptying here.
        g.pop("_per_request", None)
        g.request_started = time.perf_counter()
        g.query_count = 0

    @app.after_request
    def _server_timing(response):
        # Shows in the browser's DevTools (Network > Timing): server time and
        # SQL query count per request, so slow pages can be told apart from
        # a slow network.
        if "request_started" in g:
            ms = (time.perf_counter() - g.request_started) * 1000
            response.headers["Server-Timing"] = f'app;dur={ms:.1f}, db;desc="{g.get("query_count", 0)} queries"'
        return response

    @app.url_defaults
    def _version_static_urls(endpoint, values):
        # ?v=<mtime> on every static URL, so the year-long browser cache
        # (SEND_FILE_MAX_AGE_DEFAULT) still picks up a changed file at once.
        if endpoint == "static" and "filename" in values and "v" not in values:
            try:
                values["v"] = int(os.stat(os.path.join(app.static_folder, values["filename"])).st_mtime)
            except OSError:
                pass

    @app.before_request
    def _require_setup():
        # Skipped entirely under TestingConfig (app.testing) — the test DB is
        # built via db.create_all(), not `flask db upgrade`, so it has no
        # alembic_version row and would otherwise never look "set up".
        if app.testing:
            return
        endpoint = request.endpoint or ""
        if endpoint in ("static",) or endpoint.startswith("setup."):
            return
        if not per_request("setup_complete", is_setup_complete):
            return redirect(url_for("setup.index"))

    @app.before_request
    def _apply_session_timeout():
        # Skip static assets — no point querying SystemConfig on every CSS/JS/
        # image request. Also skip /setup: it's exempt from _require_setup
        # above (it has to be reachable *before* the DB is set up), so it can
        # still be hit with a stale login-session cookie and no SystemConfig
        # table yet — this avoids querying it in that case. PERMANENT_
        # SESSION_LIFETIME is read fresh by Flask each time the response's
        # session cookie is written, so refreshing it here (before the view
        # runs) keeps it in sync with the DB-configured value without needing
        # a restart when an admin changes it.
        endpoint = request.endpoint or ""
        if endpoint not in ("static",) and not endpoint.startswith("setup.") and current_user.is_authenticated:
            app.permanent_session_lifetime = timedelta(
                minutes=get_system_config().session_timeout_minutes
            )

    def _log_unhandled_exception(sender, exception, **extra):
        # got_request_exception only fires for genuinely unhandled errors —
        # HTTPExceptions raised via abort()/permission_required (403, 404,
        # ...) are resolved before Flask ever sends this signal, so normal
        # app flow doesn't spam this as "an accident".
        log_error(source=request.endpoint or request.path, exc=exception)

    # weak=False: this is a local closure with no other strong reference —
    # blinker's default weak-reference connection would let it get garbage
    # collected the moment create_app() returns, silently disconnecting it.
    got_request_exception.connect(_log_unhandled_exception, app, weak=False)

    @app.errorhandler(CredentialEncryptionError)
    def _handle_credential_encryption_error(exc):
        # A missing/malformed/rotated CREDENTIAL_ENCRYPTION_KEY is always a
        # deployment/config problem, not a bug in whatever form the user
        # just submitted — every encrypt()/decrypt() call site (system
        # config, AI settings, Git sources, registries, deployment servers)
        # would otherwise surface this as a raw, unstyled 500 page instead
        # of an actionable flash on the page the user was already on.
        log_error(source=request.endpoint or request.path, exc=exc)
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("main.index"))

    @app.errorhandler(403)
    def _handle_forbidden(exc):
        # Instead of Flask's bare "Forbidden" page: the reason, inside the
        # app's own layout (or as JSON for a page's fetch() calls). Status
        # stays 403. permission_required puts a readable reason in
        # description; a plain abort(403) is a per-item access check.
        message = exc.description
        if not message or message == Forbidden.description:
            message = "You don't have access to this item."
        # htmx (hx-boost) loads pages with fetch-mode requests too, but marks
        # them with HX-Request: those still want the page.
        wants_json = "/api/" in request.path or (
            not request.headers.get("HX-Request")
            and (
                request.is_json
                or request.headers.get("Sec-Fetch-Mode", "navigate") != "navigate"
                or request.accept_mimetypes.best == "application/json"
            )
        )
        if wants_json:
            return jsonify(ok=False, error=message, message=message), 403
        back_url = request.referrer if (request.referrer or "").startswith(request.host_url) else url_for("main.index")
        return render_template("errors/403.html", message=message, back_url=back_url), 403

    from app.blueprints.account import account_bp
    from app.blueprints.ai_settings import ai_settings_bp
    from app.blueprints.auth import auth_bp
    from app.blueprints.builders import builders_bp
    from app.blueprints.deployment_manifests import deployment_manifests_bp
    from app.blueprints.deployment_map import deployment_map_bp
    from app.blueprints.deployment_pods import deployment_pods_bp
    from app.blueprints.deployment_runs import deployment_runs_bp
    from app.blueprints.deployment_servers import deployment_servers_bp
    from app.blueprints.dockerfiles import dockerfiles_bp
    from app.blueprints.documentation import documentation_bp
    from app.blueprints.git_sources import git_sources_bp
    from app.blueprints.helm_charts import helm_charts_bp
    from app.blueprints.images import images_bp
    from app.blueprints.logs import logs_bp
    from app.blueprints.main import main_bp
    from app.blueprints.menus import menus_bp
    from app.blueprints.permissions import permissions_bp
    from app.blueprints.registries import registries_bp
    from app.blueprints.releases import releases_bp
    from app.blueprints.roles import roles_bp
    from app.blueprints.setup import setup_bp
    from app.blueprints.system_config import system_config_bp
    from app.blueprints.users import users_bp
    from app.blueprints.versions import versions_bp
    from app.blueprints.workflows import workflows_bp
    from app.services.build.worker import start_worker
    from app.services.deployment.pod_check import start_worker as start_pod_check_worker
    from app.services.deployment.worker import start_status_poller as start_deployment_status_poller
    from app.services.deployment.worker import start_worker as start_deployment_worker
    from app.services.discord.worker import start_worker as start_discord_worker
    from app.services.log_retention import start_log_retention
    from app.services.telegram.worker import start_worker as start_telegram_worker
    from app.services.workflow.worker import start_worker as start_workflow_worker

    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(setup_bp)
    app.register_blueprint(account_bp, url_prefix="/account")
    app.register_blueprint(users_bp, url_prefix="/users")
    app.register_blueprint(roles_bp, url_prefix="/roles")
    app.register_blueprint(logs_bp, url_prefix="/logs")
    app.register_blueprint(menus_bp, url_prefix="/menus")
    app.register_blueprint(permissions_bp, url_prefix="/permissions")
    app.register_blueprint(ai_settings_bp, url_prefix="/ai-settings")
    app.register_blueprint(git_sources_bp, url_prefix="/github")
    app.register_blueprint(registries_bp, url_prefix="/registries")
    app.register_blueprint(versions_bp, url_prefix="/versions")
    app.register_blueprint(dockerfiles_bp, url_prefix="/dockerfiles")
    app.register_blueprint(builders_bp, url_prefix="/builders")
    app.register_blueprint(images_bp, url_prefix="/images")
    app.register_blueprint(releases_bp, url_prefix="/releases")
    app.register_blueprint(deployment_map_bp, url_prefix="/deployment-map")
    app.register_blueprint(documentation_bp, url_prefix="/documentation")
    app.register_blueprint(system_config_bp, url_prefix="/config")
    app.register_blueprint(deployment_servers_bp, url_prefix="/deployment-servers")
    app.register_blueprint(deployment_manifests_bp, url_prefix="/deployment-manifests")
    app.register_blueprint(helm_charts_bp, url_prefix="/helm-charts")
    app.register_blueprint(deployment_runs_bp, url_prefix="/deployment-runs")
    app.register_blueprint(deployment_pods_bp, url_prefix="/deployment-pods")
    app.register_blueprint(workflows_bp, url_prefix="/workflows")

    # RUN_WORKERS=0 on the web process when worker.py runs them in a process
    # of their own (docker-compose `worker` service, k8s `worker` container),
    # so builds and kubectl calls don't share threads/DB pool with pages.
    if os.environ.get("RUN_WORKERS", "1") == "1":
        start_worker(app)
        start_deployment_worker(app)
        start_deployment_status_poller(app)
        start_pod_check_worker(app)
        start_workflow_worker(app)
        start_telegram_worker(app)
        start_discord_worker(app)
        start_log_retention(app)

    return app
