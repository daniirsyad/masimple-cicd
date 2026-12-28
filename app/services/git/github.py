import os
import re
import shutil
from datetime import datetime

import git
import requests

from app.services.git.base import GitProvider

DEFAULT_LOG_LIMIT = 20
GITHUB_API_BASE_URL = "https://api.github.com"
URL_CREDENTIALS = re.compile(r"(?<=://)[^/@\s]+@")


def git_reason(exc):
    """Why git failed, in its own words, without credentials: "" if it said nothing."""
    # Its first complaint is the cause; the ones after it follow from it.
    said = re.search(r"\b(?:remote|fatal|error): *(\S.*)", str(exc.stderr or ""))
    return URL_CREDENTIALS.sub("", said.group(1).rstrip("' "))[:300] if said else ""


class GitHubProvider(GitProvider):
    """Talks to github.com over HTTPS: GitPython for clone/sync/log against an
    already-registered local clone, the REST API for list_repos() (the one
    method that runs before any local clone exists).
    """

    def __init__(self, token=None):
        self.token = token or os.environ.get("GITHUB_TOKEN")

    def _authenticated_url(self, repo_url):
        if not self.token or not repo_url.startswith("https://"):
            return repo_url
        return repo_url.replace("https://", f"https://x-access-token:{self.token}@", 1)

    def origin(self, repo):
        """The clone's remote, set to use the token saved now. The clone keeps
        the one it was made with, which stops working once it's replaced."""
        origin = repo.remote()
        url = self._authenticated_url(URL_CREDENTIALS.sub("", origin.url))
        if self.token and url != origin.url:
            origin.set_url(url)
        return origin

    def list_repos(self):
        if not self.token:
            raise RuntimeError("No GitHub token configured — cannot list repositories.")
        response = requests.get(
            f"{GITHUB_API_BASE_URL}/user/repos",
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json"},
            params={"per_page": "100", "sort": "full_name"},
            timeout=10,
        )
        response.raise_for_status()
        return [
            {
                "full_name": repo["full_name"],
                "default_branch": repo["default_branch"],
                "private": repo["private"],
            }
            for repo in response.json()
        ]

    def clone_repo(self, repo_name, local_path):
        clone_url = self._authenticated_url(f"https://github.com/{repo_name}.git")
        try:
            repo = git.Repo.clone_from(clone_url, local_path)
        except git.GitCommandError as exc:
            # GitPython's exception embeds the full command it ran, including
            # the authenticated URL — never let the token reach a log/UI.
            raise RuntimeError(
                f"Failed to clone repository {repo_name!r}. Check the name, token, and network access. {git_reason(exc)}".strip()
            ) from None
        return repo.active_branch.name

    def sync_repo(self, local_path, branch, repo_name=None):
        if repo_name and not self._repo_exists(local_path):
            # The persistent clone is missing on disk (e.g. no external
            # storage has been mounted onto REPO_CLONE_ROOT yet, so it didn't
            # survive a container restart) — self-heal by re-cloning into the
            # same path rather than failing this sync/build. rmtree first in
            # case local_path exists but is broken/partial (clone_from
            # refuses to clone into a non-empty directory).
            shutil.rmtree(local_path, ignore_errors=True)
            self.clone_repo(repo_name, local_path)

        repo = self._open_repo(local_path)
        try:
            origin = self.origin(repo)
            origin.fetch()
            # DWIM: `git checkout <branch>` auto-creates a local tracking
            # branch from origin/<branch> the first time it's asked for.
            repo.git.checkout(branch)
            origin.pull(branch)
        except git.GitCommandError as exc:
            raise RuntimeError(
                f"Failed to sync repository at {local_path!r} to branch {branch!r}. {git_reason(exc)}".strip()
            ) from None

    def list_branches(self, local_path):
        repo = self._open_repo(local_path)
        return sorted(ref.remote_head for ref in repo.remote().refs if ref.remote_head != "HEAD")

    def list_tags(self, local_path):
        repo = self._open_repo(local_path)
        return sorted(tag.name for tag in repo.tags)

    def get_latest_commit(self, local_path, branch):
        repo = self._open_repo(local_path)
        try:
            commit = repo.commit(branch)
        except (git.BadName, ValueError):
            # `branch` may only exist as a remote-tracking ref (origin/<branch>)
            # if it's never been checked out locally yet.
            commit = repo.commit(f"origin/{branch}")
        return commit.hexsha

    def get_commits(self, local_path, since_ref=None, until_ref=None, limit=None):
        # Looked up here (not as a `limit=DEFAULT_LOG_LIMIT` default parameter
        # value) so a caller-supplied None still falls back to whatever
        # DEFAULT_LOG_LIMIT is *right now* — matters both for tests that
        # monkeypatch the module constant and for SystemConfig.commit_log_limit
        # changing at runtime with no restart needed.
        if limit is None:
            limit = DEFAULT_LOG_LIMIT

        repo = self._open_repo(local_path)
        until_ref = until_ref or "HEAD"
        try:
            if since_ref:
                commits = list(repo.iter_commits(f"{since_ref}..{until_ref}"))
            else:
                commits = list(repo.iter_commits(until_ref, max_count=limit))
        except git.GitCommandError:
            # since_ref may no longer be reachable (force-push, rebase, etc.) —
            # fall back to a bounded recent log rather than failing the build.
            commits = list(repo.iter_commits(until_ref, max_count=limit))
        return [
            {
                "sha": commit.hexsha,
                "author_name": commit.author.name,
                "author_email": commit.author.email,
                "message": commit.message.strip(),
                "committed_at": datetime.utcfromtimestamp(commit.committed_date),
            }
            for commit in reversed(commits)
        ]

    def get_changed_files(self, local_path, since_ref, until_ref):
        if not since_ref:
            return None
        repo = self._open_repo(local_path)
        try:
            output = repo.git.diff("--name-status", f"{since_ref}..{until_ref or 'HEAD'}")
        except git.GitCommandError:
            return None
        # Renames/copies are "R100\told\tnew" — keep the letter and the new path.
        return [(parts[0][0], parts[-1]) for parts in (line.split("\t") for line in output.splitlines() if line)]

    @staticmethod
    def _open_repo(local_path):
        try:
            return git.Repo(local_path)
        except (git.InvalidGitRepositoryError, git.NoSuchPathError):
            raise RuntimeError(f"No git repository found at {local_path!r}.") from None

    @staticmethod
    def _repo_exists(local_path):
        try:
            git.Repo(local_path)
            return True
        except (git.InvalidGitRepositoryError, git.NoSuchPathError):
            return False
