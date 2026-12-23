import pytest

from app.utils import runtime


def test_a_crashed_worker_loop_is_started_again(app, monkeypatch, caplog):
    outcomes = iter([RuntimeError("database down"), RuntimeError("still down"), None])
    waits = []
    monkeypatch.setattr(runtime.time, "sleep", waits.append)

    def loop(got_app):
        assert got_app is app
        outcome = next(outcomes)
        if outcome:
            raise outcome

    runtime.keep_running(app, loop)
    assert waits == [runtime.RESTART_DELAY_SECONDS] * 2
    assert next(outcomes, "used up") == "used up"
    assert "database down" in caplog.text


def test_discord_closes_its_connection_before_a_restart(app, monkeypatch):
    """Else the restarted loop opens a second one and every command runs twice."""
    from types import SimpleNamespace

    from app.services.discord import worker

    stopped = []

    class Gateway:
        def __init__(self, *_args, **_kwargs):
            pass

        def run(self):
            pass

        def stop(self):
            stopped.append(True)

    def database_down(*_args, **_kwargs):
        raise RuntimeError("database down")

    configs = iter([SimpleNamespace(discord_bot_commands_enabled=True, encrypted_discord_bot_token="x")])
    monkeypatch.setattr(worker, "get_system_config", lambda: next(configs, None) or database_down())
    monkeypatch.setattr(worker, "decrypt", lambda _value: "token")
    monkeypatch.setattr(worker, "DiscordGateway", Gateway)
    monkeypatch.setattr(worker, "log_error", database_down)
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    with pytest.raises(RuntimeError):
        worker._supervise(app)
    assert stopped == [True]
