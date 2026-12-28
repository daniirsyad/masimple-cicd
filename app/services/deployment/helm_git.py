"""Helm charts read from a folder of a registered Git repository
(HelmGitChart). The repository's existing clone is fetched, never checked
out, so a build using the same clone at the same time is left alone; the
chart folder is read with `git archive` and repackaged into the same .tgz an
upload becomes (load_chart_upload), so everything after that (prepare_chart,
show_values, the deploy worker) can't tell the two apart.

ponytail: no lock around the fetch. A build fetching the same clone at the
same moment can make one of them fail with git's lock error; retrying works.
Add a per-repository lock if that turns out to happen in practice.
"""
import io
import os
import posixpath
import shutil
from datetime import timezone
from typing import Any

import git
import yaml

from app.services.deployment.helm import ChartArchiveError, HelmChart, HelmError, load_chart_upload
from app.services.git.github import git_reason
from app.services.git.helpers import provider_for_git_source


def clean_chart_path(path):
    """"./deploy/charts/web/" -> "deploy/charts/web"; "" is the repository root.
    Raises HelmError for a path that leaves the repository."""
    path = (path or "").strip().strip("/")
    while path.startswith("./"):
        path = path[2:]
    if ".." in path.split("/") or path.startswith("/"):
        raise HelmError("The chart folder must be inside the repository.")
    return "" if path == "." else path


def _fetched_clone(repository):
    """The repository's clone, fetched (branches and tags). A missing clone
    is cloned again first, as builds do."""
    if not os.path.isdir(os.path.join(repository.local_path, ".git")):
        shutil.rmtree(repository.local_path, ignore_errors=True)
        try:
            provider_for_git_source(repository.git_source).clone_repo(repository.full_name, repository.local_path)
        except RuntimeError as exc:
            raise HelmError(str(exc)) from None
    repo = git.Repo(repository.local_path)
    try:
        provider_for_git_source(repository.git_source).origin(repo).fetch(tags=True, force=True)
    except git.GitCommandError as exc:
        # git's own message holds the remote URL, which holds the token.
        raise HelmError(
            f"Couldn't fetch {repository.full_name}. Check the connection's token on Git Sources, then try again. "
            f"{git_reason(exc)}".strip()
        ) from None
    return repo


def _commit(repo, ref):
    # origin/<branch> first: a local branch left by a build may be behind.
    for candidate in (f"origin/{ref}", f"refs/tags/{ref}", ref):
        try:
            return repo.commit(candidate)
        except (git.BadName, ValueError, git.GitCommandError):
            continue
    return None


def _chart_folders(repo, commit):
    """Folders holding a Chart.yaml at this commit, subcharts left out."""
    folders = sorted(
        posixpath.dirname(name)
        for name in repo.git.ls_tree("-r", "--name-only", commit.hexsha).splitlines()
        if posixpath.basename(name) == "Chart.yaml"
    )
    tops: list[str] = []
    for folder in folders:
        if not any(top == "" or folder.startswith(top + "/") for top in tops):
            tops.append(folder)
    return tops


def inspect_git_chart(repository, ref, path, with_archive=False):
    """What the chart form shows for a repository + branch/tag + folder:
    {"refs", "charts", "chart" (or None), "error" (or None)}. "chart" has the
    name, version, folder and commit; with_archive=True adds the packaged
    .tgz as "archive". A blank folder picks the only chart there is.
    Raises HelmError only when the repository itself can't be read."""
    repo = _fetched_clone(repository)
    origin = repo.remote()
    refs = sorted({r.remote_head for r in origin.refs if r.remote_head != "HEAD"} | {t.name for t in repo.tags})
    result: dict[str, Any] = {"refs": refs, "charts": [], "chart": None, "error": None}

    ref = (ref or "").strip()
    if not ref:
        result["error"] = "Enter a branch or tag."
        return result
    commit = _commit(repo, ref)
    if commit is None:
        result["error"] = f"No branch or tag called {ref} in {repository.full_name}."
        return result

    charts = result["charts"] = _chart_folders(repo, commit)
    path = clean_chart_path(path)
    if not path and len(charts) == 1:
        path = charts[0]
    if path not in charts:
        if not charts:
            result["error"] = f"No Chart.yaml anywhere in {repository.full_name} on {ref}."
        elif not path:
            result["error"] = f"{len(charts)} charts on {ref}. Enter the folder of the one to use."
        else:
            result["error"] = f"No Chart.yaml in {path} on {ref}."
        return result

    try:
        if with_archive:
            stream = io.BytesIO()
            repo.archive(stream, treeish=commit.hexsha, format="zip", **({"path": path} if path else {}))
            archive, info = load_chart_upload(stream.getvalue())
        else:
            chart_yaml = repo.git.show(f"{commit.hexsha}:{posixpath.join(path, 'Chart.yaml')}")
            info = yaml.safe_load(chart_yaml) or {}
            archive = None
    except (ChartArchiveError, yaml.YAMLError, git.GitCommandError) as exc:
        result["error"] = f"The chart in {path or 'the repository root'} can't be read: {exc}"
        return result
    if not isinstance(info, dict) or not info.get("name"):
        result["error"] = f"The Chart.yaml in {path or 'the repository root'} has no name."
        return result

    result["chart"] = {
        "name": str(info["name"]),
        "version": str(info.get("version") or ""),
        "path": path,
        "commit": commit.hexsha[:7],
        "subject": commit.summary,
        # Naive UTC, like every model timestamp, for time_ago().
        "committed_at": commit.committed_datetime.astimezone(timezone.utc).replace(tzinfo=None),
    }
    if with_archive:
        result["chart"]["archive"] = archive
    return result


def helm_chart_from_git(git_chart):
    """The HelmChart a deploy installs: the chart folder at its branch's
    newest commit (or its tag). Raises HelmError."""
    if git_chart.repository is None:
        raise HelmError(
            f"Helm chart {git_chart.chart_name} needs a new repository: {git_chart.repository_name} "
            "was removed from Git Sources. Edit it on Helm Charts."
        )
    found = inspect_git_chart(git_chart.repository, git_chart.git_ref, git_chart.chart_path, with_archive=True)
    chart = found["chart"]
    if chart is None:
        raise HelmError(f"Helm chart {git_chart.chart_name}: {found['error']}")
    return HelmChart(
        repo="", name=chart["name"], version=chart["version"], archive=chart["archive"],
        source_name=f"{git_chart.repository_name} at {chart['commit']}",
    )
