import uuid
from datetime import datetime

from sqlalchemy.dialects.postgresql import UUID

from app.extensions import db


class SystemConfig(db.Model):
    """Singleton row of app-wide settings, edited via the /config page."""

    __tablename__ = "system_configs"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    timezone = db.Column(db.String, nullable=False, default="UTC")
    session_timeout_minutes = db.Column(db.Integer, nullable=False, default=60)
    build_engine = db.Column(db.String, nullable=False, default="docker")
    # Docker daemon the "docker" build engine talks to, e.g.
    # "tcp://build-host:2376", "ssh://user@host", "unix:///var/run/docker.sock".
    # NULL = fall back to the DOCKER_HOST env var / default local socket.
    docker_host = db.Column(db.String, nullable=True)
    # This app's own public URL (no trailing slash, e.g.
    # "https://cicd.example.com"), admin-entered since nothing in this app
    # can reliably infer it — a request's Host header varies across
    # environments (bare-metal dev, a Podman trial reached by IP, a real
    # cluster's domain) and isn't available at all from a background worker
    # thread. Used to build clickable links in Discord bot notifications
    # (app/services/discord/helpers.py's _external_url()) via Flask's
    # test_request_context(base_url=...) rather than a global
    # app.config["SERVER_NAME"] — the latter would make Flask start
    # rejecting real requests whose Host header doesn't match it exactly.
    # NULL means "no links" — every caller treats that as optional, never
    # an error.
    app_base_url = db.Column(db.String, nullable=True)
    # The navbar and sidebar both show the app title ("MASIMPLE CICD") — redundant
    # whenever the sidebar is visible (desktop) since it has its own. When
    # enabled, the navbar's copy is hidden client-side while the sidebar is
    # open (see sidebar.js) so exactly one is ever showing.
    hide_navbar_title_when_sidebar_open = db.Column(db.Boolean, nullable=False, default=True)
    # How often the deployment live-status poller re-checks whether each
    # deployed manifest's resources are still present on their target
    # server(s) — see app/services/deployment/worker.py._status_poll_loop.
    # Re-read fresh every poll cycle so a change here takes effect without a
    # restart (same pattern as session_timeout_minutes in app/__init__.py's
    # _apply_session_timeout).
    deployment_status_check_interval_seconds = db.Column(db.Integer, nullable=False, default=60)
    # Max commits GitProvider.get_commits()/get_commit_messages() reads when
    # there's no prior build to diff against (first build on a branch) or the
    # prior one's commit is no longer reachable (force-push/rebase) — see
    # GitHubProvider.get_commits's DEFAULT_LOG_LIMIT fallback. Read fresh on
    # every call site (app.utils.system_config.get_system_config()), same
    # "no restart needed" pattern as deployment_status_check_interval_seconds.
    commit_log_limit = db.Column(db.Integer, nullable=False, default=20)
    # Login lockout: a User's failed_login_attempts counter locks the
    # account once it reaches this value — see User.failed_login_attempts
    # and app/blueprints/auth/routes.py's login(). Read fresh on every
    # login attempt via get_system_config(), same "no restart needed"
    # pattern as commit_log_limit above.
    max_login_attempts = db.Column(db.Integer, nullable=False, default=5)
    # Log retention (Configuration > Logs): Activity/Error Log rows older
    # than this many days are deleted hourly by app/services/log_retention.py.
    # Null keeps that log forever (the default, so nothing is deleted until
    # someone sets a period).
    activity_log_retention_days = db.Column(db.Integer, nullable=True)
    error_log_retention_days = db.Column(db.Integer, nullable=True)
    # Telegram Bot API integration (app/services/telegram/) — used for
    # security notifications (wrong password, lockout, login — see
    # security_notification_user_id below), forgot-password reset links,
    # and running/checking Workflows plus manual Build/Deployment actions
    # via bot commands. Discord (app/services/discord/, below) is a second,
    # independent provider covering the exact same features. Disabled by
    # default so adding a token alone doesn't start sending messages.
    telegram_notifications_enabled = db.Column(db.Boolean, nullable=False, default=False)
    # Fernet-encrypted via app/utils/crypto.py, same convention as every
    # other stored credential in this app (encrypted_token/
    # encrypted_credentials/encrypted_api_key) — never returned to a
    # template, only decrypted right before an outbound Telegram API call.
    encrypted_telegram_bot_token = db.Column(db.String, nullable=True)
    # The single User whose Telegram chat (User.telegram_chat_id) receives
    # security alerts about EVERY account's wrong-password/lockout/login
    # events — see app.services.telegram.helpers.notify_security_contact().
    # Deliberately not "notify each affected user about their own
    # activity" — a security contact watching every account is the whole
    # point. NULL disables these alerts even if telegram_notifications_enabled
    # is on. Distinct from the forgot-password flow, which always messages
    # the account owner directly via their own telegram_chat_id (only they
    # can act on that link, so it can't be redirected here).
    security_notification_user_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    security_notification_user = db.relationship("User", foreign_keys=[security_notification_user_id])
    # Separate from telegram_notifications_enabled above: gates the
    # long-polling background thread (app/services/telegram/worker.py) that
    # lets a linked user run/check Workflows via Telegram bot commands
    # (/run, /status), reusing the same encrypted_telegram_bot_token. Kept
    # as its own toggle so enabling outbound security/reset notifications
    # doesn't also silently start accepting inbound commands, and vice
    # versa. Off by default, same reasoning as telegram_notifications_enabled.
    telegram_bot_commands_enabled = db.Column(db.Boolean, nullable=False, default=False)
    # Telegram's getUpdates offset — the highest update_id already
    # processed. Persisted (not just kept in-memory) so a process restart
    # doesn't re-deliver, and re-execute, already-handled /run commands.
    # NULL means "no updates processed yet".
    telegram_last_update_id = db.Column(db.Integer, nullable=True)
    # Discord Bot API integration (app/services/discord/) — the Discord
    # counterpart to the four Telegram fields above, same purpose and same
    # "off by default" reasoning. security_notification_user_id above is
    # shared across both providers (whichever channel that user has linked
    # and enabled receives the alert); there is no Discord equivalent of
    # telegram_last_update_id, since a Gateway WebSocket's Resume state
    # (session_id/sequence number) is inherently in-memory/per-connection —
    # a fresh Identify on process restart is a valid, cheap fallback,
    # unlike losing Telegram's persisted long-poll offset.
    discord_notifications_enabled = db.Column(db.Boolean, nullable=False, default=False)
    # Fernet-encrypted via app/utils/crypto.py, same convention as
    # encrypted_telegram_bot_token above.
    encrypted_discord_bot_token = db.Column(db.String, nullable=True)
    # Separate from discord_notifications_enabled, same reasoning as
    # telegram_bot_commands_enabled above: gates the persistent Gateway
    # WebSocket connection (app/services/discord/worker.py) that lets a
    # linked user run/check Workflows and trigger Builds/Deployments via
    # Discord slash commands.
    discord_bot_commands_enabled = db.Column(db.Boolean, nullable=False, default=False)
    # Discord's numeric Application ID (from the Developer Portal's General
    # Information page) — NOT a secret, unlike the bot token above; needed
    # for the slash-command bulk-registration and interaction-followup REST
    # endpoints (PUT/POST/PATCH /applications/{id}/... and
    # /webhooks/{id}/...).
    discord_application_id = db.Column(db.String, nullable=True)
    updated_at = db.Column(
        db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
