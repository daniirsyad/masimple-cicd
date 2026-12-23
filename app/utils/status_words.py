# Run/build/deploy status codes in the words people read.
STATUS_WORDS = {
    "success": "Succeeded",
    "failed": "Failed",
    "partial_failure": "Partly failed",
    "completed_with_failures": "Finished with failures",
    "running": "Running",
    "queued": "Queued",
    "waiting": "Waiting its turn",
    "skipped": "Skipped",
    "awaiting_review": "Waiting for review",
    "kept": "Not run again",
}


def status_word(status):
    """Jinja filter: `{{ run.status|status_word }}`; unknown codes pass through."""
    return STATUS_WORDS.get(status, status)


# A deployment run's action, labelled next to its status on the run pages.
# A plain deploy (and an Update, which is one) gets no label.
DEPLOY_ACTION_WORDS = {"stop": "Stop", "restart": "Restart", "detect": "Detected"}
