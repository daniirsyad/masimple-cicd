import os
import shutil
import uuid
from datetime import datetime

from flask import current_app, flash, redirect, render_template, request, url_for

from app.blueprints.git_sources import git_sources_bp
from app.blueprints.git_sources.forms import GitSourceForm
from app.extensions import db
from app.models import Builder, GitSource, HelmGitChart, ImageBuild, Repository
from app.services.git.helpers import provider_for_git_source
from app.utils.crypto import encrypt
from app.utils.decorators import permission_required
from app.utils.deletion import builder_impact, builders_using, unlink_builders
from app.utils.error_logger import error_detail_link, log_error
from app.utils.logger import log_activity

CREATE_CONNECTION_PREFIX = "create-connection-"


def _edit_prefix(source_id):
    return f"connection-{source_id}-"


def _repo_clone_root():
    return current_app.config["REPO_CLONE_ROOT"]


def _provider_for(git_source):
    return provider_for_git_source(git_source)


def _list_repos_for(git_source):
    """Live list_repos() call for one connection, tolerant of a bad/expired
    token so one broken connection doesn't take down the whole page.
    """
    try:
        return _provider_for(git_source).list_repos(), None
    except Exception as exc:
        entry = log_error(
            source="git_sources.list_repos",
            exc=exc,
            description=f"Failed to list repositories for connection '{git_source.name}': {exc}",
        )
        return [], error_detail_link(str(exc), entry)


def _parse_uuid(value):
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError):
        return None


def _render_index(create_form=None, open_modal=None, invalid_edit=None):
    if create_form is None:
        create_form = GitSourceForm(prefix=CREATE_CONNECTION_PREFIX)

    sources = GitSource.query.filter_by(is_active=True).order_by(GitSource.name).all()

    invalid_id, invalid_form = invalid_edit or (None, None)

    connections = []
    for source in sources:
        if source.id == invalid_id:
            edit_form = invalid_form
        else:
            edit_form = GitSourceForm(obj=source, prefix=_edit_prefix(source.id))
            edit_form.token.data = ""  # never re-populate the encrypted value into the form

        repositories = Repository.query.filter_by(git_source_id=source.id).order_by(Repository.full_name).all()
        # What deleting the connection / removing each repo would affect,
        # shown in their confirms.
        chart_counts = dict(
            db.session.query(HelmGitChart.repository_id, db.func.count())
            .filter(HelmGitChart.repository_id.in_([repo.id for repo in repositories]))
            .group_by(HelmGitChart.repository_id)
        )
        remove_repo_impacts = {
            repo.id: " ".join(
                part
                for part in (
                    builder_impact(builders_using(Builder.repository_id, repo.id), "repository"),
                    f"{chart_counts[repo.id]} Helm chart(s) read from it will need a new repository before they "
                    "can deploy." if chart_counts.get(repo.id) else None,
                )
                if part
            )
            or None
            for repo in repositories
        }
        repo_count = len(repositories)
        builder_count = sum(builders_using(Builder.repository_id, repo.id) for repo in repositories)
        delete_source_impact = (
            f"Its {repo_count} registered repositor{'y' if repo_count == 1 else 'ies'} will be removed"
            + (f", and {builder_count} Builder(s) will need a new repository." if builder_count else ".")
            if repo_count
            else None
        )

        connections.append(
            {
                "source": source,
                "repositories": repositories,
                "delete_source_impact": delete_source_impact,
                "remove_repo_impacts": remove_repo_impacts,
                "edit_form": edit_form,
            }
        )

    return render_template(
        "git_sources/index.html",
        connections=connections,
        create_form=create_form,
        open_modal=open_modal,
    )


@git_sources_bp.route("/")
@permission_required("gitsource.manage")
def index():
    return _render_index()


@git_sources_bp.route("/connections/<uuid:source_id>/available")
@permission_required("gitsource.manage")
def available_repos(source_id):
    """The connection's repos not registered yet, from a live GitHub call.
    The index page loads this after it shows (hx-get), so a slow or broken
    token delays only this list, not the page."""
    source = GitSource.query.get_or_404(source_id)
    available, list_error = _list_repos_for(source)
    registered = {repo.full_name for repo in Repository.query.filter_by(git_source_id=source.id)}
    entry = {
        "source": source,
        "unregistered_repos": [repo for repo in available if repo["full_name"] not in registered],
        "list_error": list_error,
    }
    return render_template("git_sources/_available_repos.html", entry=entry)


@git_sources_bp.route("/connections/create", methods=["POST"])
@permission_required("gitsource.manage")
def create_connection():
    form = GitSourceForm(prefix=CREATE_CONNECTION_PREFIX)

    if form.validate_on_submit():
        if not form.token.data:
            flash("A token is required to add a new connection.", "error")
            return _render_index(create_form=form, open_modal="create-connection-modal")

        source = GitSource(
            name=form.name.data,
            provider_type="github",
            encrypted_token=encrypt(form.token.data),
        )
        db.session.add(source)
        db.session.commit()

        log_activity(
            action="CREATE_GIT_SOURCE",
            target_type="git_source",
            target_id=str(source.id),
            description=f"Added GitHub connection '{source.name}'",
        )

        flash(f"Connection '{source.name}' added.", "success")
        return redirect(url_for("git_sources.index"))

    return _render_index(create_form=form, open_modal="create-connection-modal")


@git_sources_bp.route("/connections/<uuid:source_id>/edit", methods=["POST"])
@permission_required("gitsource.manage")
def edit_connection(source_id):
    source = GitSource.query.get_or_404(source_id)
    form = GitSourceForm(prefix=_edit_prefix(source_id))

    if form.validate_on_submit():
        source.name = form.name.data
        if form.token.data:
            source.encrypted_token = encrypt(form.token.data)
        db.session.commit()

        log_activity(
            action="UPDATE_GIT_SOURCE",
            target_type="git_source",
            target_id=str(source.id),
            description=f"Updated GitHub connection '{source.name}'",
        )

        flash(f"Connection '{source.name}' updated.", "success")
        return redirect(url_for("git_sources.index"))

    return _render_index(open_modal=f"edit-connection-modal-{source_id}", invalid_edit=(source_id, form))


@git_sources_bp.route("/connections/<uuid:source_id>/delete", methods=["POST"])
@permission_required("gitsource.manage")
def delete_connection(source_id):
    source = GitSource.query.get_or_404(source_id)

    name = source.name
    source_id_str = str(source.id)
    repositories = Repository.query.filter_by(git_source_id=source.id).all()
    for repository in repositories:
        _remove_repository(repository)
    db.session.delete(source)
    db.session.commit()

    log_activity(
        action="DELETE_GIT_SOURCE",
        target_type="git_source",
        target_id=source_id_str,
        description=f"Deleted GitHub connection '{name}'"
        + (f" and its {len(repositories)} repositor{'y' if len(repositories) == 1 else 'ies'}" if repositories else ""),
    )

    flash(f"Connection '{name}' deleted.", "success")
    return redirect(url_for("git_sources.index"))


@git_sources_bp.route("/archived")
@permission_required("gitsource.manage")
def archived():
    sources = GitSource.query.filter_by(is_active=False).order_by(GitSource.name).all()
    return render_template("git_sources/archived.html", sources=sources)


@git_sources_bp.route("/connections/<uuid:source_id>/archive", methods=["POST"])
@permission_required("gitsource.manage")
def archive_connection(source_id):
    source = GitSource.query.get_or_404(source_id)
    source.is_active = False
    db.session.commit()

    log_activity(
        action="ARCHIVE_GIT_SOURCE",
        target_type="git_source",
        target_id=str(source.id),
        description=f"Archived GitHub connection '{source.name}'",
    )

    flash(f"'{source.name}' archived.", "info")
    return redirect(url_for("git_sources.index"))


@git_sources_bp.route("/connections/<uuid:source_id>/restore", methods=["POST"])
@permission_required("gitsource.manage")
def restore_connection(source_id):
    source = GitSource.query.get_or_404(source_id)
    source.is_active = True
    db.session.commit()

    log_activity(
        action="RESTORE_GIT_SOURCE",
        target_type="git_source",
        target_id=str(source.id),
        description=f"Restored GitHub connection '{source.name}'",
    )

    flash(f"'{source.name}' restored.", "success")
    return redirect(url_for("git_sources.archived"))


@git_sources_bp.route("/repos/register", methods=["POST"])
@permission_required("gitsource.manage")
def register_repo():
    source_id = _parse_uuid(request.form.get("git_source_id"))
    if source_id is None:
        flash("Invalid connection.", "error")
        return redirect(url_for("git_sources.index"))
    source = GitSource.query.get_or_404(source_id)
    if not source.is_active:
        flash(f"'{source.name}' is archived — restore it before registering new repositories.", "error")
        return redirect(url_for("git_sources.index"))

    full_name = (request.form.get("full_name") or "").strip()
    if not full_name:
        flash("Missing repository name.", "error")
        return redirect(url_for("git_sources.index"))

    existing = Repository.query.filter_by(git_source_id=source.id, full_name=full_name).first()
    if existing is not None:
        flash(f"'{full_name}' is already registered.", "error")
        return redirect(url_for("git_sources.index"))

    repository = Repository(
        git_source_id=source.id,
        full_name=full_name,
        local_path="",
        status="cloning",
    )
    db.session.add(repository)
    db.session.flush()  # assign repository.id so the clone path can use it
    os.makedirs(_repo_clone_root(), exist_ok=True)
    repository.local_path = os.path.join(_repo_clone_root(), str(repository.id))
    db.session.commit()

    try:
        default_branch = _provider_for(source).clone_repo(full_name, repository.local_path)
    except Exception as exc:
        repository.status = "error"
        db.session.commit()
        entry = log_error(
            source="git_sources.register_repo",
            exc=exc,
            description=f"Failed to register '{full_name}' under connection '{source.name}': {exc}",
        )
        flash(error_detail_link(f"Failed to register '{full_name}': {exc}", entry), "error")
        return redirect(url_for("git_sources.index"))

    repository.status = "ready"
    repository.default_branch = default_branch
    repository.last_synced_at = datetime.utcnow()
    db.session.commit()

    log_activity(
        action="REGISTER_REPOSITORY",
        target_type="repository",
        target_id=str(repository.id),
        description=f"Registered repository '{full_name}' under connection '{source.name}'",
    )

    flash(f"Repository '{full_name}' registered and cloned.", "success")
    return redirect(url_for("git_sources.index"))


@git_sources_bp.route("/repos/<uuid:repository_id>/resync", methods=["POST"])
@permission_required("gitsource.manage")
def resync_repo(repository_id):
    repository = Repository.query.get_or_404(repository_id)

    # Re-sync must not run concurrently with a build touching the same local
    # clone. This shares the same status='running' signal the build worker
    # itself uses to serialize builds (see the partial unique index on
    # ImageBuild) — Step 10's worker rewrite reuses this exact check.
    if ImageBuild.query.filter_by(status="running").first() is not None:
        flash("A build is currently running — try Re-sync again once it finishes.", "error")
        return redirect(url_for("git_sources.index"))

    try:
        _provider_for(repository.git_source).sync_repo(
            repository.local_path, repository.default_branch, repo_name=repository.full_name
        )
    except Exception as exc:
        repository.status = "error"
        db.session.commit()
        entry = log_error(
            source="git_sources.resync_repo",
            exc=exc,
            description=f"Re-sync failed for '{repository.full_name}': {exc}",
        )
        flash(error_detail_link(f"Re-sync failed: {exc}", entry), "error")
        return redirect(url_for("git_sources.index"))

    repository.status = "ready"
    repository.last_synced_at = datetime.utcnow()
    db.session.commit()

    log_activity(
        action="RESYNC_REPOSITORY",
        target_type="repository",
        target_id=str(repository.id),
        description=f"Re-synced repository '{repository.full_name}'",
    )

    flash(f"Repository '{repository.full_name}' re-synced.", "success")
    return redirect(url_for("git_sources.index"))


def _remove_repository(repository):
    """Unlinks its Builders, deletes its local clone and the row (not committed)."""
    unlinked = unlink_builders(Builder.repository_id, repository.id, "Repository", repository.full_name)
    # Its Helm charts stay (Needs a new repository); deploys using them fail with that reason.
    HelmGitChart.query.filter_by(repository_id=repository.id).update({"repository_id": None}, synchronize_session=False)
    shutil.rmtree(repository.local_path, ignore_errors=True)
    db.session.delete(repository)
    return unlinked


@git_sources_bp.route("/repos/<uuid:repository_id>/remove", methods=["POST"])
@permission_required("gitsource.manage")
def remove_repo(repository_id):
    repository = Repository.query.get_or_404(repository_id)

    full_name = repository.full_name
    repository_id_str = str(repository.id)
    unlinked = _remove_repository(repository)
    db.session.commit()

    log_activity(
        action="REMOVE_REPOSITORY_REGISTRATION",
        target_type="repository",
        target_id=repository_id_str,
        description=f"Removed registration for repository '{full_name}'",
    )

    flash(
        f"Registration for '{full_name}' removed."
        + (f" {unlinked} Builder(s) need a new repository." if unlinked else ""),
        "success",
    )
    return redirect(url_for("git_sources.index"))
