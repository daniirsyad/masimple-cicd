import uuid

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from app.blueprints.system_config import system_config_bp
from app.blueprints.system_config.forms import SystemConfigForm
from app.extensions import db
from app.models import User
from app.services.build.engine import check_docker_connection
from app.utils.crypto import encrypt
from app.utils.decorators import permission_required
from app.utils.logger import log_activity
from app.utils.system_config import get_system_config

NO_SECURITY_CONTACT_VALUE = ""

# The Configuration page's tabs, in order, and which form fields each holds
# (a failed save opens the first tab with an error). "ai" is the AI Settings
# blueprint's providers and prompt templates, with forms of their own.
TABS = [
    ("general", "General"),
    ("builds", "Builds & deploys"),
    ("security", "Security"),
    ("notifications", "Notifications"),
    ("logs", "Logs"),
    ("ai", "AI"),
]
TAB_FIELDS = {
    "general": ("timezone", "app_base_url", "hide_navbar_title_when_sidebar_open"),
    "builds": ("build_engine", "docker_host", "deployment_status_check_interval_seconds", "commit_log_limit"),
    "security": ("session_timeout_minutes", "max_login_attempts"),
    "notifications": (
        "security_notification_user_id", "telegram_notifications_enabled", "telegram_bot_token",
        "telegram_bot_commands_enabled", "discord_notifications_enabled", "discord_bot_token",
        "discord_application_id", "discord_bot_commands_enabled",
    ),
    "logs": ("activity_log_retention_days", "error_log_retention_days"),
}


def _security_contact_choices():
    return [(NO_SECURITY_CONTACT_VALUE, "— None (disabled) —")] + [
        (str(user.id), user.username) for user in User.query.order_by(User.username).all()
    ]


def _config_form(config):
    form = SystemConfigForm(obj=config)
    form.security_notification_user_id.choices = _security_contact_choices()
    # obj=config's populate doesn't reliably coerce a UUID column into the
    # string this SelectField's choices use (same gotcha EditUserForm's
    # role_id already works around in app/blueprints/users/routes.py) — set
    # it explicitly so the current recipient shows as selected.
    if not form.is_submitted():
        form.security_notification_user_id.data = (
            str(config.security_notification_user_id) if config.security_notification_user_id else NO_SECURITY_CONTACT_VALUE
        )
    return form


def render_config_page(active_tab=None, form=None, open_modal=None, **ai_context):
    """The Configuration page. Its settings tabs need system.manage and its
    AI tab aiprovider.manage; each shows only to users who have it. The AI
    Settings routes render through here too (active_tab="ai") so a failed
    AI form reopens on this page."""
    can_config = current_user.has_permission("system.manage")
    can_ai = current_user.has_permission("aiprovider.manage")
    tabs = [(key, label) for key, label in TABS if (can_ai if key == "ai" else can_config)]
    tab_keys = [key for key, _ in tabs]
    if form is None and can_config:
        form = _config_form(get_system_config())
    if form is not None and form.errors:
        active_tab = next((t for t, fields in TAB_FIELDS.items() if any(f in form.errors for f in fields)), active_tab)
    if active_tab not in tab_keys:
        active_tab = tab_keys[0]
    if can_ai and not ai_context:
        from app.blueprints.ai_settings.routes import ai_settings_context

        ai_context = ai_settings_context()
    return render_template(
        "system_config/index.html", form=form, tabs=tabs, active_tab=active_tab, open_modal=open_modal, **ai_context
    )


@system_config_bp.route("/", methods=["GET", "POST"])
@permission_required("system.manage", "aiprovider.manage")
def index():
    if request.method == "POST" and not current_user.has_permission("system.manage"):
        abort(403)
    if request.method == "GET":
        return render_config_page(active_tab=request.args.get("tab"))

    config = get_system_config()
    form = _config_form(config)
    active_tab = request.form.get("tab")

    if form.validate_on_submit():
        config.timezone = form.timezone.data
        config.session_timeout_minutes = form.session_timeout_minutes.data
        config.build_engine = form.build_engine.data
        config.docker_host = form.docker_host.data.strip() if form.docker_host.data else None
        config.app_base_url = form.app_base_url.data.rstrip("/") if form.app_base_url.data else None
        config.hide_navbar_title_when_sidebar_open = form.hide_navbar_title_when_sidebar_open.data
        config.deployment_status_check_interval_seconds = form.deployment_status_check_interval_seconds.data
        config.commit_log_limit = form.commit_log_limit.data
        config.max_login_attempts = form.max_login_attempts.data
        config.activity_log_retention_days = form.activity_log_retention_days.data or None
        config.error_log_retention_days = form.error_log_retention_days.data or None
        config.telegram_notifications_enabled = form.telegram_notifications_enabled.data
        if form.telegram_bot_token.data:
            config.encrypted_telegram_bot_token = encrypt(form.telegram_bot_token.data)
        config.telegram_bot_commands_enabled = form.telegram_bot_commands_enabled.data
        config.discord_notifications_enabled = form.discord_notifications_enabled.data
        if form.discord_bot_token.data:
            config.encrypted_discord_bot_token = encrypt(form.discord_bot_token.data)
        config.discord_bot_commands_enabled = form.discord_bot_commands_enabled.data
        config.discord_application_id = form.discord_application_id.data or None
        config.security_notification_user_id = (
            uuid.UUID(form.security_notification_user_id.data) if form.security_notification_user_id.data else None
        )
        db.session.commit()

        log_activity(
            action="UPDATE_SYSTEM_CONFIG",
            target_type="system_config",
            target_id=str(config.id),
            description=(
                f"Updated system configuration (timezone={config.timezone}, "
                f"session_timeout_minutes={config.session_timeout_minutes}, "
                f"build_engine={config.build_engine}, "
                f"docker_host={config.docker_host}, "
                f"hide_navbar_title_when_sidebar_open={config.hide_navbar_title_when_sidebar_open}, "
                f"deployment_status_check_interval_seconds={config.deployment_status_check_interval_seconds}, "
                f"commit_log_limit={config.commit_log_limit}, "
                f"max_login_attempts={config.max_login_attempts}, "
                f"activity_log_retention_days={config.activity_log_retention_days}, "
                f"error_log_retention_days={config.error_log_retention_days}, "
                f"telegram_notifications_enabled={config.telegram_notifications_enabled}, "
                f"telegram_bot_commands_enabled={config.telegram_bot_commands_enabled}, "
                f"discord_notifications_enabled={config.discord_notifications_enabled}, "
                f"discord_bot_commands_enabled={config.discord_bot_commands_enabled}, "
                f"discord_application_id={config.discord_application_id}, "
                f"security_notification_user_id={config.security_notification_user_id})"
            ),
        )

        flash("System configuration updated.", "success")
        return redirect(url_for("system_config.index", tab=active_tab if active_tab in TAB_FIELDS else None))

    return render_config_page(active_tab=active_tab, form=form)


@system_config_bp.route("/test-docker", methods=["POST"])
@permission_required("system.manage")
def test_docker():
    # Tests the value currently typed in the form (not necessarily saved yet);
    # blank = whatever DOCKER_HOST/default socket the app would fall back to.
    ok, message = check_docker_connection((request.form.get("docker_host") or "").strip() or None)
    return jsonify(ok=ok, message=message)
