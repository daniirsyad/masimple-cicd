"""Error Log rows grouped into the problems behind them: a worker that fails
every few seconds is one problem, not 200 rows."""
import re
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from sqlalchemy.dialects.postgresql import aggregate_order_by

from app.extensions import db
from app.models import ErrorLog
from app.utils.timezone import to_local, took

DAYS = 7
RECENT = timedelta(hours=1)
TITLE_LENGTH = 200

# Where an error came from (the first part of ErrorLog.source), in words.
# Anything else is a blueprint: "the registries page".
AREAS = {
    "telegram": "the Telegram bot",
    "discord": "the Discord bot",
    "workflow": "the workflow worker",
    "worker": "the build worker",
    "deployment": "the deploy worker",
    "log_retention": "the log clean-up",
    "build_prefill": "the build form",
    "main": "Home",
}


def area_of(source):
    first = source.split(".")[0]
    if first in AREAS:
        return AREAS[first]
    return "the app" if "/" in first else f"the {first.replace('_', ' ')} page"


def title_of(message):
    """The part of an error's message that names the problem."""
    text = next((line.strip() for line in message.splitlines() if line.strip()), "Unknown error")
    text = re.sub(r"^.*?poll loop iteration failed[^:]*: ", "", text)
    text = re.sub(r"^\([\w.]+\) ", "", text)  # "(psycopg2.errors.UndefinedColumn) column ..."
    # A Python object after the reason: "Could not reach Telegram: ('Connection aborted.', ..."
    text = re.split(r": (?=\(['\"]|\w+\()", text)[0]
    return text if len(text) <= TITLE_LENGTH else text[:TITLE_LENGTH].rstrip() + "..."


def _key(title):
    # ponytail: ids and lone numbers are ignored, names aren't, so one fault on two servers is two problems.
    title = re.sub(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b|\b0x[0-9a-f]+\b", "#", title)
    return re.sub(r"(?<![\w.-])\d+(?![\w-])", "#", title)


def recent_problems():
    """The last DAYS days' problems, latest seen first. One query, however many rows."""
    now = datetime.utcnow()
    today = to_local(now)
    midnight = today.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=DAYS - 1)
    since = midnight.astimezone(dt_timezone.utc).replace(tzinfo=None)
    days = [(today - timedelta(days=ago)).date() for ago in range(DAYS - 1, -1, -1)]

    local = db.func.timezone(str(today.tzinfo), db.func.timezone("UTC", ErrorLog.created_at))
    rows = (
        db.session.query(
            ErrorLog.source.label("source"),
            db.func.left(ErrorLog.message, 600).label("message"),
            db.cast(local, db.Date).label("day"),
            db.func.count().label("times"),
            db.func.min(ErrorLog.created_at).label("first"),
            db.func.max(ErrorLog.created_at).label("last"),
            db.func.array_agg(aggregate_order_by(ErrorLog.id, ErrorLog.created_at.desc())).label("ids"),
        )
        .filter(ErrorLog.created_at >= since)
        .group_by("source", db.text("2"), "day")
        .order_by(db.text("last DESC"))
    )
    problems: dict = {}
    for row in rows:
        title = title_of(row.message)
        problem = problems.setdefault((row.source, _key(title)), {
            "title": title[0].upper() + title[1:],
            "source": row.source,
            "area": area_of(row.source),
            "times": 0,
            "first": row.first,
            "last": row.last,
            "latest_id": row.ids[0],
            "per_day": dict.fromkeys(days, 0),
        })
        problem["times"] += row.times
        problem["first"] = min(problem["first"], row.first)
        if row.day in problem["per_day"]:
            problem["per_day"][row.day] += row.times
    for problem in problems.values():
        span = problem["last"] - problem["first"]
        problem["span"] = f"{span.days + 1} days" if span >= timedelta(days=1) else took(problem["first"], problem["last"])
        problem["recent"] = now - problem["last"] < RECENT
    return list(problems.values())
