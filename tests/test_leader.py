import threading

import sqlalchemy

from app.extensions import db
from app.utils import leader

TEST_KEY = 917_442_199


def test_become_leader_holds_the_lock_for_other_processes(app):
    leader.become_leader(app, TEST_KEY)
    try:
        with app.app_context(), db.engine.connect() as other:
            # Another session (another gunicorn process) can't take it.
            assert other.execute(sqlalchemy.text("SELECT pg_try_advisory_lock(:k)"), {"k": TEST_KEY}).scalar() is False
    finally:
        leader._held.pop(TEST_KEY).close()


def test_become_leader_again_does_not_wait_for_its_own_lock(app):
    leader.become_leader(app, TEST_KEY)
    again = threading.Thread(target=leader.become_leader, args=(app, TEST_KEY), daemon=True)
    again.start()
    again.join(timeout=5)
    try:
        assert not again.is_alive()
    finally:
        leader._held.pop(TEST_KEY).close()
