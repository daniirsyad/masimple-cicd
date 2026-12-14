"""Helm charts read from a folder of a registered Git repository: finding the
chart on a branch or tag, the Helm Charts page's Add/Edit/Delete, picking one
on a manifest, and what happens when the repository is removed."""
import subprocess

import pytest

from app.extensions import db
from app.models import DeploymentManifest, DeploymentServer, GitSource, HelmGitChart, Repository
from app.services.deployment.helm import HelmChart, HelmError, read_chart_archive
from app.services.deployment.helm_git import inspect_git_chart
from app.services.deployment.resolver import resolve_manifest
from app.utils.crypto import encrypt

MANAGE = ("deployment_manifest.view", "deployment_manifest.manage")


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _commit(work, files, message):
    for path, text in files.items():
        target = work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    _git(work, "add", "-A")
    _git(work, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-m", message)
    _git(work, "push", "-q", "--tags", "origin", "HEAD:main")


@pytest.fixture
def origin(tmp_path):
    """A bare "GitHub" repo with two charts on main and a v1 tag, plus a work
    tree to push more commits from. Returns the work tree."""
    bare, work = tmp_path / "origin.git", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    _git(tmp_path, "clone", "-q", str(bare), str(work))
    _commit(work, {
        "deploy/charts/web/Chart.yaml": "apiVersion: v2\nname: web\nversion: 1.0.0\n",
        "deploy/charts/web/values.yaml": "replicas: 1\n",
        "deploy/charts/web/charts/sub/Chart.yaml": "apiVersion: v2\nname: sub\nversion: 0.1.0\n",
        "deploy/charts/worker/Chart.yaml": "apiVersion: v2\nname: worker\nversion: 2.0.0\n",
        "src/app.py": "print('hi')\n",
    }, "First charts")
    _git(work, "tag", "v1")
    _git(work, "push", "-q", "origin", "v1")
    return work


@pytest.fixture
def repository_id(app, origin, tmp_path):
    """A registered Repository whose clone already exists (as after
    registering it on Git Sources)."""
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin.parent / "origin.git"), str(clone))
    with app.app_context():
        source = GitSource(name="acme", encrypted_token=None)
        repo = Repository(git_source=source, full_name="acme/shop", local_path=str(clone), status="ready")
        db.session.add_all([source, repo])
        db.session.commit()
        return repo.id


def _inspect(app, repository_id, ref, path, **kwargs):
    with app.app_context():
        return inspect_git_chart(Repository.query.get(repository_id), ref, path, **kwargs)


class TestInspect:
    def test_finds_the_chart_in_a_folder_on_a_branch(self, app, repository_id):
        found = _inspect(app, repository_id, "main", "deploy/charts/web/")
        assert found["error"] is None
        assert (found["chart"]["name"], found["chart"]["version"], found["chart"]["path"]) == (
            "web", "1.0.0", "deploy/charts/web",
        )
        # Subcharts aren't offered as charts of their own.
        assert found["charts"] == ["deploy/charts/web", "deploy/charts/worker"]
        assert {"main", "v1"} <= set(found["refs"])

    def test_a_branch_follows_new_commits_and_a_tag_stays(self, app, repository_id, origin):
        _commit(origin, {"deploy/charts/web/Chart.yaml": "apiVersion: v2\nname: web\nversion: 1.1.0\n"}, "Bump web")
        assert _inspect(app, repository_id, "main", "deploy/charts/web")["chart"]["version"] == "1.1.0"
        assert _inspect(app, repository_id, "v1", "deploy/charts/web")["chart"]["version"] == "1.0.0"

    def test_a_blank_folder_needs_a_choice_when_there_are_several(self, app, repository_id):
        found = _inspect(app, repository_id, "main", "")
        assert found["chart"] is None and found["error"] == "2 charts on main. Enter the folder of the one to use."

    def test_a_folder_without_a_chart_and_an_unknown_branch(self, app, repository_id):
        assert _inspect(app, repository_id, "main", "deploy/chart")["error"] == "No Chart.yaml in deploy/chart on main."
        assert _inspect(app, repository_id, "mian", "")["error"] == "No branch or tag called mian in acme/shop."

    def test_a_path_outside_the_repository_is_refused(self, app, repository_id):
        with pytest.raises(HelmError, match="inside the repository"):
            _inspect(app, repository_id, "main", "../etc")

    def test_the_archive_is_the_chart_folder_only(self, app, repository_id):
        archive = _inspect(app, repository_id, "main", "deploy/charts/web", with_archive=True)["chart"]["archive"]
        info = read_chart_archive(archive)
        assert (info["name"], info["version"]) == ("web", "1.0.0")


class TestHelmChartsPage:
    def _add(self, client, repository_id, path="deploy/charts/web"):
        return client.post("/helm-charts/git/add", data={
            "git-chart-new-repository_id": str(repository_id),
            "git-chart-new-git_ref": "main",
            "git-chart-new-chart_path": path,
        }, follow_redirects=True)

    def test_add_reads_the_name_from_chart_yaml(self, perm_client, app, repository_id):
        response = self._add(perm_client(*MANAGE), repository_id)
        assert "web added." in response.get_data(as_text=True)
        with app.app_context():
            chart = HelmGitChart.query.one()
            assert (chart.chart_name, chart.chart_path, chart.repository_name) == ("web", "deploy/charts/web", "acme/shop")

    def test_add_with_a_wrong_folder_shows_why(self, perm_client, app, repository_id):
        response = self._add(perm_client(*MANAGE), repository_id, path="nope")
        assert "No Chart.yaml in nope on main." in response.get_data(as_text=True)
        with app.app_context():
            assert HelmGitChart.query.count() == 0

    def test_inspect_endpoint(self, perm_client, repository_id):
        data = perm_client(*MANAGE).get(
            f"/helm-charts/git/inspect?repository_id={repository_id}&ref=main&path=deploy/charts/worker"
        ).get_json()
        assert data["ok"] and data["chart"]["name"] == "worker" and data["chart"]["when"]


@pytest.fixture
def git_chart_id(app, repository_id):
    with app.app_context():
        chart = HelmGitChart(
            repository_id=repository_id, repository_name="acme/shop", git_ref="main",
            chart_path="deploy/charts/web", chart_name="web",
        )
        db.session.add(chart)
        db.session.commit()
        return chart.id


@pytest.fixture
def server_id(app):
    with app.app_context():
        server = DeploymentServer(name="k8s", connection_type="kube", encrypted_credentials=encrypt("fake"))
        db.session.add(server)
        db.session.commit()
        return server.id


def _create_manifest(client, server_id, git_chart_id):
    prefix = "create-manifest-"
    return client.post("/deployment-manifests/create", data={
        f"{prefix}name": "web", f"{prefix}source_type": "helm", f"{prefix}yaml_content": "",
        f"{prefix}chart": f"git:{git_chart_id}", f"{prefix}helm_release_name": "web",
        f"{prefix}helm_namespace": "apps", f"{prefix}server_ids": [str(server_id)],
    }, content_type="multipart/form-data", follow_redirects=True)


class TestManifestUsingAGitChart:
    def test_picked_on_the_form_and_deployed_from_the_branch(self, perm_client, app, server_id, git_chart_id):
        response = _create_manifest(perm_client(*MANAGE), server_id, git_chart_id)
        assert "Manifest &#39;web&#39; created." in response.get_data(as_text=True)
        with app.app_context():
            manifest = DeploymentManifest.query.one()
            assert (manifest.helm_chart_source, manifest.helm_git_chart_id, manifest.helm_chart_name) == (
                "git", git_chart_id, "web",
            )
            chart = HelmChart.for_manifest(manifest)
            assert (chart.name, chart.version) == ("web", "1.0.0") and chart.archive
            assert chart.source_label().startswith("acme/shop at ")
            # The branch stands in for the version, so a deploy's version
            # string stays the same until the images or the branch change.
            assert resolve_manifest(manifest)[1]["helm chart"] == "web@main"

    def test_list_page_says_where_the_chart_comes_from(self, perm_client, server_id, git_chart_id):
        client = perm_client(*MANAGE)
        _create_manifest(client, server_id, git_chart_id)
        html = client.get("/deployment-manifests/").get_data(as_text=True)
        assert 'from <span class="font-mono">acme/shop</span> on <span class="font-mono">main</span>' in html

    def test_removing_the_repository_keeps_the_chart_but_it_cant_deploy(
        self, perm_client, app, server_id, git_chart_id, repository_id
    ):
        client = perm_client(*MANAGE, "gitsource.manage")
        _create_manifest(client, server_id, git_chart_id)
        client.post(f"/github/repos/{repository_id}/remove")
        with app.app_context():
            chart = HelmGitChart.query.get(git_chart_id)
            manifest = DeploymentManifest.query.one()
            assert chart.needs_repository and manifest.helm_git_chart_id == git_chart_id
            assert manifest.needs_chart.startswith("Needs a new repository: acme/shop")
            with pytest.raises(HelmError, match="needs a new repository"):
                HelmChart.for_manifest(manifest)

    def test_deleting_the_chart_unlinks_its_manifests(self, perm_client, app, server_id, git_chart_id):
        client = perm_client(*MANAGE)
        _create_manifest(client, server_id, git_chart_id)
        response = client.post(f"/helm-charts/git/{git_chart_id}/delete", follow_redirects=True)
        assert "1 manifest(s) need a new chart." in response.get_data(as_text=True)
        with app.app_context():
            manifest = DeploymentManifest.query.one()
            assert manifest.helm_git_chart_id is None and manifest.needs_chart.startswith("Needs a new chart")
