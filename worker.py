"""Background workers in their own process: build, deploy, live-status,
pod check, workflow, Telegram, Discord, log retention. The web process runs with
RUN_WORKERS=0."""
import os
import signal
import sys

os.environ["RUN_WORKERS"] = "1"

from app import create_app  # noqa: E402
from app.utils import runtime  # noqa: E402

runtime.WORKER_PROCESS = True

create_app()  # starts the worker threads (daemon threads)
# As a container's PID 1, Python ignores SIGTERM unless it has a handler.
# A build cut off here is picked up by the workers' stale-job recovery.
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
while True:
    signal.pause()
