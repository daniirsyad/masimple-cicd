from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

import pytest
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.models import Permission, Role, SystemConfig, User
from app.utils.system_config import get_system_config
from app.utils.timezone import format_local, to_local

CONFIG_PASSWORD = "ConfigPass123!"


@pytest.fixture
def config_user(app):
    with app.app_context():
        permission = Permission(code="system.manage", description="Manage system configuration")
        db.session.add(permission)
        role = Role(name="ConfigAdmin", description="Test system config admin role")
        role.permissions = [permission]
        db.session.add(role)
        db.session.flush()

        user = User(
            username="config_test",
            password_hash=generate_password_hash(CONFIG_PASSWORD),
            is_active=True,
            role_id=role.id,
        )
        db.session.add(user)
        db.session.commit()
        return user.id


@pytest.fixture
def config_client(client, config_user):
    client.post(
        "/login", data={"username": "config_test", "password": CONFIG_PASSWORD}, follow_redirects=True
    )
    return client


class TestPermissionGating:
    def test_index_requires_permission(self, noperm_client):
        assert noperm_client.get("/config/").status_code == 403

    def test_update_requires_permission(self, noperm_client):
        response = noperm_client.post(
            "/config/", data={"timezone": "UTC", "session_timeout_minutes": "30"}
        )
        assert response.status_code == 403


class TestSingletonGetter:
    def test_creates_default_row_on_first_access(self, app):
        with app.app_context():
            assert SystemConfig.query.count() == 0
            config = get_system_config()
            assert config.timezone == "UTC"
            assert config.session_timeout_minutes == 60
            assert config.build_engine == "docker"
            assert config.hide_navbar_title_when_sidebar_open is True
            assert SystemConfig.query.count() == 1

    def test_returns_the_same_row_on_repeat_access(self, app):
        with app.app_context():
            first = get_system_config()
            second = get_system_config()
            assert first.id == second.id
            assert SystemConfig.query.count() == 1


class TestIndexPage:
    def test_get_renders_current_values(self, config_client, app):
        with app.app_context():
            config = get_system_config()
            config.timezone = "Asia/Jakarta"
            config.session_timeout_minutes = 45
            db.session.commit()

        response = config_client.get("/config/")
        assert response.status_code == 200
        assert b"Asia/Jakarta" in response.data

    def test_post_updates_timezone_and_session_timeout(self, config_client, app):
        response = config_client.post(
            "/config/",
            data={
                "timezone": "Asia/Jakarta",
                "session_timeout_minutes": "120",
                "build_engine": "docker",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200

        with app.app_context():
            config = get_system_config()
            assert config.timezone == "Asia/Jakarta"
            assert config.session_timeout_minutes == 120

    def test_post_updates_build_engine(self, config_client, app):
        with app.app_context():
            config = get_system_config()
            config.build_engine = "kaniko"
            db.session.commit()

        response = config_client.post(
            "/config/",
            data={"timezone": "UTC", "session_timeout_minutes": "60", "build_engine": "docker"},
            follow_redirects=True,
        )
        assert response.status_code == 200

        with app.app_context():
            assert get_system_config().build_engine == "docker"

    def test_post_saves_docker_host(self, config_client, app):
        base = {"timezone": "UTC", "session_timeout_minutes": "60", "build_engine": "docker",
                "deployment_status_check_interval_seconds": "60", "commit_log_limit": "20",
                "max_login_attempts": "5"}
        config_client.post("/config/", data={**base, "docker_host": "tcp://build-host:2376"})
        with app.app_context():
            assert get_system_config().docker_host == "tcp://build-host:2376"

        config_client.post("/config/", data={**base, "docker_host": ""})
        with app.app_context():
            assert get_system_config().docker_host is None

    def test_post_rejects_docker_host_without_scheme(self, config_client, app):
        response = config_client.post("/config/", data={
            "timezone": "UTC", "session_timeout_minutes": "60", "build_engine": "docker",
            "deployment_status_check_interval_seconds": "60", "commit_log_limit": "20",
            "max_login_attempts": "5", "docker_host": "build-host:2376"})
        assert b"Must start with unix://, tcp:// or ssh://" in response.data
        with app.app_context():
            assert get_system_config().docker_host is None

    def test_test_docker_reports_unreachable_daemon(self, config_client):
        response = config_client.post("/config/test-docker", data={"docker_host": "tcp://127.0.0.1:1"})
        assert response.json["ok"] is False
        assert "Cannot reach Docker daemon" in response.json["message"]

    def test_index_renders_docker_tls_setup_guide(self, config_client):
        html = config_client.get("/config/").get_data(as_text=True)
        assert 'id="docker-guide"' in html
        # Placeholders are filled client-side; the copy buttons need their script.
        assert "subjectAltName = __SAN__" in html
        assert "kubectl -n __NS__ create secret generic docker-tls" in html
        assert "js/copy-to-clipboard.js" in html

    def test_docker_host_and_guide_only_shown_for_docker_engine(self, config_client, app):
        import re

        def docker_only_classes():
            html = config_client.get("/config/").get_data(as_text=True)
            return re.findall(r'class="([^"]*)" data-docker-only', html)

        shown = docker_only_classes()
        assert len(shown) == 2 and not any("hidden" in c.split() for c in shown)

        with app.app_context():
            get_system_config().build_engine = "kaniko"
            db.session.commit()
        assert all("hidden" in c.split() for c in docker_only_classes())

    def test_test_docker_requires_permission(self, noperm_client):
        assert noperm_client.post("/config/test-docker", data={}).status_code == 403

    def test_post_accepts_kaniko_as_a_valid_choice(self, config_client, app):
        """"kaniko" runs as its own Kubernetes Job (see KanikoBuildEngine,
        app/services/build/engine.py) rather than a bare subprocess of this
        app, so — unlike before — it's a normal, selectable Build Engine.
        """
        with app.app_context():
            assert get_system_config().build_engine == "docker"

        response = config_client.post(
            "/config/",
            data={"timezone": "UTC", "session_timeout_minutes": "60", "build_engine": "kaniko"},
            follow_redirects=True,
        )
        assert response.status_code == 200

        with app.app_context():
            assert get_system_config().build_engine == "kaniko"

    def test_post_can_enable_hide_navbar_title(self, config_client, app):
        response = config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "hide_navbar_title_when_sidebar_open": "y",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        with app.app_context():
            assert get_system_config().hide_navbar_title_when_sidebar_open is True

    def test_post_omitting_the_checkbox_disables_it(self, config_client, app):
        with app.app_context():
            config = get_system_config()
            config.hide_navbar_title_when_sidebar_open = True
            db.session.commit()

        response = config_client.post(
            "/config/",
            data={"timezone": "UTC", "session_timeout_minutes": "60", "build_engine": "docker"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        with app.app_context():
            assert get_system_config().hide_navbar_title_when_sidebar_open is False

    def test_navbar_reflects_the_configured_flag(self, config_client, app):
        with app.app_context():
            config = get_system_config()
            config.hide_navbar_title_when_sidebar_open = False
            db.session.commit()

        response = config_client.get("/")
        assert b'data-hide-when-sidebar-open="false"' in response.data

        with app.app_context():
            config = get_system_config()
            config.hide_navbar_title_when_sidebar_open = True
            db.session.commit()

        response = config_client.get("/")
        assert b'data-hide-when-sidebar-open="true"' in response.data

    def test_post_rejects_out_of_range_timeout(self, config_client, app):
        response = config_client.post(
            "/config/",
            data={"timezone": "UTC", "session_timeout_minutes": "0", "build_engine": "docker"},
        )
        assert response.status_code == 200  # re-renders form with validation error

        with app.app_context():
            assert get_system_config().session_timeout_minutes != 0

    def test_post_updates_commit_log_limit(self, config_client, app):
        response = config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "deployment_status_check_interval_seconds": "60",
                "commit_log_limit": "50",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        with app.app_context():
            assert get_system_config().commit_log_limit == 50

    def test_post_rejects_out_of_range_commit_log_limit(self, config_client, app):
        response = config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "deployment_status_check_interval_seconds": "60",
                "commit_log_limit": "0",
            },
        )
        assert response.status_code == 200  # re-renders form with validation error
        with app.app_context():
            assert get_system_config().commit_log_limit != 0

    def test_post_updates_max_login_attempts(self, config_client, app):
        response = config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "max_login_attempts": "10",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        with app.app_context():
            assert get_system_config().max_login_attempts == 10

    def test_post_can_enable_telegram_notifications(self, config_client, app):
        response = config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "max_login_attempts": "5",
                "telegram_notifications_enabled": "y",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        with app.app_context():
            assert get_system_config().telegram_notifications_enabled is True

    def test_post_with_bot_token_stores_it_encrypted(self, config_client, app):
        config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "max_login_attempts": "5",
                "telegram_bot_token": "123456:ABC-DEF",
            },
            follow_redirects=True,
        )
        with app.app_context():
            from app.utils.crypto import decrypt

            config = get_system_config()
            assert config.encrypted_telegram_bot_token is not None
            assert config.encrypted_telegram_bot_token != "123456:ABC-DEF"
            assert decrypt(config.encrypted_telegram_bot_token) == "123456:ABC-DEF"

    def test_post_with_malformed_encryption_key_flashes_instead_of_500(self, config_client, app, monkeypatch):
        monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", "<GENERATE_A_FERNET_KEY>")

        response = config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "max_login_attempts": "5",
                "telegram_bot_token": "123456:ABC-DEF",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert b"Internal Server Error" not in response.data
        assert b"CREDENTIAL_ENCRYPTION_KEY" in response.data

        with app.app_context():
            assert get_system_config().encrypted_telegram_bot_token is None

    def test_post_with_blank_bot_token_keeps_the_existing_one(self, config_client, app):
        with app.app_context():
            from app.utils.crypto import encrypt

            config = get_system_config()
            config.encrypted_telegram_bot_token = encrypt("original-token")
            db.session.commit()

        config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "max_login_attempts": "5",
                "telegram_bot_token": "",
            },
            follow_redirects=True,
        )

        with app.app_context():
            from app.utils.crypto import decrypt

            assert decrypt(get_system_config().encrypted_telegram_bot_token) == "original-token"

    def test_bot_token_is_never_rendered_back_into_the_page(self, config_client, app):
        with app.app_context():
            from app.utils.crypto import encrypt

            config = get_system_config()
            config.encrypted_telegram_bot_token = encrypt("super-secret-token")
            db.session.commit()

        response = config_client.get("/config/")
        assert b"super-secret-token" not in response.data

    def test_post_sets_the_security_notification_recipient(self, config_client, app, config_user):
        response = config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "max_login_attempts": "5",
                "security_notification_user_id": str(config_user),
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        with app.app_context():
            assert get_system_config().security_notification_user_id == config_user

    def test_post_can_clear_the_security_notification_recipient(self, config_client, app, config_user):
        with app.app_context():
            config = get_system_config()
            config.security_notification_user_id = config_user
            db.session.commit()

        config_client.post(
            "/config/",
            data={
                "timezone": "UTC",
                "session_timeout_minutes": "60",
                "build_engine": "docker",
                "max_login_attempts": "5",
                "security_notification_user_id": "",
            },
            follow_redirects=True,
        )
        with app.app_context():
            assert get_system_config().security_notification_user_id is None

    def test_get_shows_the_current_recipient_selected(self, config_client, app, config_user):
        with app.app_context():
            config = get_system_config()
            config.security_notification_user_id = config_user
            db.session.commit()

        response = config_client.get("/config/")
        assert response.status_code == 200
        assert f'selected value="{config_user}"'.encode() in response.data

    def test_post_logs_activity(self, config_client, app):
        config_client.post(
            "/config/",
            data={
                "timezone": "Asia/Jakarta",
                "session_timeout_minutes": "90",
                "build_engine": "docker",
            },
            follow_redirects=True,
        )
        with app.app_context():
            from app.models import ActivityLog

            entry = ActivityLog.query.filter_by(action="UPDATE_SYSTEM_CONFIG").first()
            assert entry is not None
            assert "Asia/Jakarta" in entry.description


class TestTimezoneConversion:
    def test_to_local_converts_naive_utc_to_configured_timezone(self, app):
        with app.app_context():
            config = get_system_config()
            config.timezone = "Asia/Jakarta"  # UTC+7, no DST
            db.session.commit()

            naive_utc = datetime(2026, 1, 1, 0, 0, 0)
            local = to_local(naive_utc)
            assert local.utcoffset() == timedelta(hours=7)
            assert local.hour == 7

    def test_to_local_returns_none_for_none(self, app):
        with app.app_context():
            assert to_local(None) is None

    def test_format_local_uses_configured_format(self, app):
        with app.app_context():
            config = get_system_config()
            config.timezone = "UTC"
            db.session.commit()

            naive_utc = datetime(2026, 1, 1, 13, 30, 0)
            assert format_local(naive_utc, "%Y-%m-%d %H:%M") == "2026-01-01 13:30"

    def test_format_local_returns_empty_string_for_none(self, app):
        with app.app_context():
            assert format_local(None) == ""

    def test_falls_back_to_utc_for_unknown_timezone_name(self, app):
        with app.app_context():
            config = get_system_config()
            config.timezone = "Not/A_Real_Zone"
            db.session.commit()

            naive_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=dt_timezone.utc)
            local = to_local(naive_utc.replace(tzinfo=None))
            assert local.utcoffset() == timedelta(0)


class TestSessionTimeout:
    def test_login_applies_configured_session_lifetime(self, config_client, app):
        with app.app_context():
            config = get_system_config()
            config.session_timeout_minutes = 15
            db.session.commit()

        # any authenticated request re-syncs app.permanent_session_lifetime
        config_client.get("/config/")
        assert app.permanent_session_lifetime == timedelta(minutes=15)


class TestTabs:
    def test_tabs_render_and_tab_param_picks_the_open_one(self, config_client):
        html = config_client.get("/config/?tab=logs").get_data(as_text=True)
        for key in ("general", "builds", "security", "notifications", "logs"):
            assert f'id="config-tab-{key}"' in html
        # No aiprovider.manage: no AI tab.
        assert 'id="config-tab-ai"' not in html
        assert 'class="tab whitespace-nowrap tab-active"\n    >Logs' in html

    def test_failed_save_opens_the_tab_with_the_error(self, config_client):
        html = config_client.post("/config/", data={
            "timezone": "UTC", "session_timeout_minutes": "60", "build_engine": "docker",
            "deployment_status_check_interval_seconds": "60", "commit_log_limit": "20",
            "max_login_attempts": "5", "activity_log_retention_days": "0", "tab": "general",
        }).get_data(as_text=True)
        assert 'id="config-panel-logs" role="tabpanel" aria-labelledby="config-tab-logs" class="config-panel flex flex-col gap-4 "' in html

    def test_ai_only_user_sees_just_the_ai_tab_and_cannot_save_settings(self, perm_client):
        client = perm_client("aiprovider.manage")
        html = client.get("/config/").get_data(as_text=True)
        assert 'id="config-tab-ai"' in html and 'id="config-tab-general"' not in html
        assert 'id="config-form"' not in html
        assert client.post("/config/", data={"timezone": "UTC"}).status_code == 403

    def test_old_ai_settings_url_redirects_to_the_ai_tab(self, perm_client):
        response = perm_client("aiprovider.manage").get("/ai-settings/")
        assert response.status_code == 302 and response.location.endswith("/config/?tab=ai")


class TestLogRetention:
    BASE = {"timezone": "UTC", "session_timeout_minutes": "60", "build_engine": "docker",
            "deployment_status_check_interval_seconds": "60", "commit_log_limit": "20",
            "max_login_attempts": "5"}

    def test_save_and_clear_retention(self, config_client, app):
        config_client.post("/config/", data={**self.BASE, "activity_log_retention_days": "90",
                                             "error_log_retention_days": "30"})
        with app.app_context():
            config = get_system_config()
            assert (config.activity_log_retention_days, config.error_log_retention_days) == (90, 30)
        # A browser sends the emptied inputs as "".
        config_client.post("/config/", data={**self.BASE, "activity_log_retention_days": "",
                                             "error_log_retention_days": ""})
        with app.app_context():
            config = get_system_config()
            assert config.activity_log_retention_days is None and config.error_log_retention_days is None

    def test_purge_deletes_only_rows_past_their_period(self, app):
        from app.models import ActivityLog, ErrorLog
        from app.services.log_retention import purge_old_logs

        now = datetime.utcnow()
        with app.app_context():
            config = get_system_config()
            config.activity_log_retention_days = 10
            config.error_log_retention_days = None  # forever
            db.session.add_all([
                ActivityLog(action="OLD", created_at=now - timedelta(days=11)),
                ActivityLog(action="NEW", created_at=now - timedelta(days=9)),
                ErrorLog(source="x", message="old", created_at=now - timedelta(days=400)),
            ])
            db.session.commit()

            assert purge_old_logs(now) == {"activity": 1, "error": 0}
            actions = {a.action for a in ActivityLog.query.all()}
            assert "OLD" not in actions and {"NEW", "PURGE_OLD_LOGS"} <= actions
            assert ErrorLog.query.count() == 1
            # Nothing left to delete: no second record.
            assert purge_old_logs(now) == {"activity": 0, "error": 0}
            assert ActivityLog.query.filter_by(action="PURGE_OLD_LOGS").count() == 1
