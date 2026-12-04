from functools import wraps

from flask import abort, render_template, request, session
from flask_login import current_user

from app.extensions import login_manager


def _permission_denied_message(code):
    """Readable 403 reason built from the permission's description, shown by
    the app-wide 403 handler (app/__init__.py) instead of Flask's bare page."""
    from app.models import Permission

    permission = Permission.query.filter_by(code=code).first()
    if permission and permission.description:
        what = permission.description[0].lower() + permission.description[1:]
        return f"You don't have permission to {what}."
    return f"You don't have permission to do this ({code})."


def permission_required(code, *other_codes):
    """Redirect to login if unauthenticated (e.g. expired session); abort 403 if
    the current user's role grants none of the given permission codes (one
    is enough, for a page that several permissions each open part of)."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                return login_manager.unauthorized()
            if not any(current_user.has_permission(c) for c in (code, *other_codes)):
                abort(403, description=_permission_denied_message(code))
            return view_func(*args, **kwargs)

        return wrapped

    return decorator


def role_required(name):
    """Redirect to login if unauthenticated (e.g. expired session); abort 403 if
    the current user's role doesn't match the given role name."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                return login_manager.unauthorized()
            if not current_user.has_role(name):
                abort(403, description=f"This requires the {name} role.")
            return view_func(*args, **kwargs)

        return wrapped

    return decorator


def loading_page_first(message):
    """For pages that wait on something slow (kubectl) before they can
    render: an htmx navigation gets the app layout with a spinner at once
    (partials/loading_page.html), which then fetches the real page with
    X-Render-Now and swaps it in. The sidebar and address bar change at
    once instead of the old page sitting there until the cluster answers.

    Full page loads (no HX-Request) render directly, and so does a request
    with a flash message waiting, since the spinner page would use it up, or
    one sent with X-Spinner-Shown (the page already shows its own spinner,
    e.g. the cluster tabs' panel).
    Put it under @permission_required, so a 403 still shows straight away.
    """

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            render_now = request.headers.get("X-Render-Now") or request.headers.get("X-Spinner-Shown")
            if request.headers.get("HX-Request") and not render_now and not session.get("_flashes"):
                return render_template("partials/loading_page.html", message=message)
            return view_func(*args, **kwargs)

        return wrapped

    return decorator
