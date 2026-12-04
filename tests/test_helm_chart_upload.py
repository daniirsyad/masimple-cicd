"""Uploaded Helm charts: checking the archive, storing every version once
for all manifests, picking one to deploy, deploying it from the stored
bytes, and the Helm Charts page."""
import io
import tarfile

import pytest

from app.blueprints.deployment_manifests import routes as manifest_routes
from app.extensions import db
from app.models import DeploymentExecution, DeploymentManifest, DeploymentServer, HelmChartUpload
from app.services.deployment.base import DeployResult
from app.services.deployment.helm import MAX_CHART_UPLOAD_BYTES, ChartArchiveError, HelmChart, read_chart_archive
from app.services.deployment.kubernetes_provider import KubernetesProvider
from app.services.deployment.worker import _run_deployment, enqueue_deployment_run
from app.utils.crypto import encrypt

MANAGE = ("deployment_manifest.view", "deployment_manifest.manage", "deployment_manifest.delete")


def make_chart(name="web", version="1.0.0", files=None, chart_yaml=None):
    """A .tgz shaped like `helm package` output: <name>/Chart.yaml + files."""
    buffer = io.BytesIO()
    contents = {f"{name}/Chart.yaml": chart_yaml or f"apiVersion: v2\nname: {name}\nversion: {version}\n"}
    contents.update(files or {})
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path, text in contents.items():
            data = text.encode()
            info = tarfile.TarInfo(path)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class TestReadChartArchive:
    def test_reads_name_and_version(self):
        info = read_chart_archive(make_chart("web", "2.3.4", {"web/values.yaml": "a: 1\n"}))
        assert (info["name"], info["version"]) == ("web", "2.3.4") and len(info["sha256"]) == 64

    @pytest.mark.parametrize("data,message", [
        (b"", "empty"),
        (b"not a tarball", "isn't a .tgz"),
        (make_chart(files={"other/Chart.yaml": "name: x\nversion: 1\n"}), "one chart folder"),
        (make_chart(chart_yaml="apiVersion: v2\nname: web\n"), "needs a name and a version"),
        (make_chart(chart_yaml="name: [unclosed\n"), "isn't valid YAML"),
    ])
    def test_rejects_what_isnt_a_packaged_chart(self, data, message):
        with pytest.raises(ChartArchiveError, match=message):
            read_chart_archive(data)

    def test_rejects_an_oversized_file(self):
        with pytest.raises(ChartArchiveError, match="larger than 10 MB"):
            read_chart_archive(b"x" * (MAX_CHART_UPLOAD_BYTES + 1))

    def test_dependencies_must_be_packaged_inside(self):
        chart_yaml = "apiVersion: v2\nname: web\nversion: 1.0.0\ndependencies:\n  - name: redis\n    version: 1.x\n"
        with pytest.raises(ChartArchiveError, match="missing from the archive: redis"):
            read_chart_archive(make_chart(chart_yaml=chart_yaml))
        packaged = make_chart(chart_yaml=chart_yaml, files={"web/charts/redis-1.2.0.tgz": "fake"})
        assert read_chart_archive(packaged)["name"] == "web"


@pytest.fixture
def server_id(app):
    with app.app_context():
        server = DeploymentServer(name="k8s", connection_type="kube", encrypted_credentials=encrypt("fake-kubeconfig"))
        db.session.add(server)
        db.session.commit()
        return server.id


def _form(prefix, server_id, chart_bytes=None, filename="web-1.0.0.tgz", **overrides):
    data = {
        f"{prefix}name": "web",
        f"{prefix}source_type": "helm",
        f"{prefix}helm_chart_source": "upload",
        f"{prefix}yaml_content": "",
        f"{prefix}helm_release_name": "web",
        f"{prefix}helm_namespace": "apps",
        f"{prefix}server_ids": [str(server_id)],
    }
    if chart_bytes is not None:
        data[f"{prefix}helm_chart_file"] = (io.BytesIO(chart_bytes), filename)
    data.update({f"{prefix}{key}": value for key, value in overrides.items()})
    return data


def _create(client, server_id, chart_bytes):
    return client.post(
        "/deployment-manifests/create", data=_form("create-manifest-", server_id, chart_bytes),
        content_type="multipart/form-data", follow_redirects=True,
    )


def _edit(client, manifest_id, server_id, chart_bytes=None, **overrides):
    return client.post(
        f"/deployment-manifests/{manifest_id}/edit",
        data=_form(f"manifest-{manifest_id}-", server_id, chart_bytes, **overrides),
        content_type="multipart/form-data", follow_redirects=True,
    )


class TestUploadThroughTheForm:
    def test_create_stores_the_chart_and_deploys_its_version(self, perm_client, app, server_id):
        chart = make_chart("web", "1.0.0")  # built once: gzip stamps the current time into it
        response = _create(perm_client(*MANAGE), server_id, chart)
        assert "Manifest &#39;web&#39; created." in response.get_data(as_text=True)
        with app.app_context():
            manifest = DeploymentManifest.query.filter_by(name="web").one()
            assert (manifest.helm_chart_source, manifest.helm_chart_name, manifest.helm_chart_version) == ("upload", "web", "1.0.0")
            assert manifest.helm_chart_repo is None
            upload = manifest.selected_chart_upload
            assert upload.filename == "web-1.0.0.tgz" and upload.data == chart

    def test_create_without_a_file_is_rejected(self, perm_client, app, server_id):
        response = _create(perm_client(*MANAGE), server_id, None)
        assert "Choose an uploaded chart, or upload a chart file (.tgz or .zip)." in response.get_data(as_text=True)
        with app.app_context():
            assert DeploymentManifest.query.count() == 0

    def test_a_bad_file_is_rejected_with_the_reason(self, perm_client, app, server_id):
        response = _create(perm_client(*MANAGE), server_id, b"not a chart")
        assert "isn&#39;t a .tgz or .zip file" in response.get_data(as_text=True)

    def test_new_versions_are_added_and_an_older_one_can_be_picked(self, perm_client, app, server_id):
        client = perm_client(*MANAGE)
        _create(client, server_id, make_chart("web", "1.0.0"))
        with app.app_context():
            manifest_id = DeploymentManifest.query.filter_by(name="web").one().id

        _edit(client, manifest_id, server_id, make_chart("web", "1.1.0"))
        with app.app_context():
            manifest = DeploymentManifest.query.get(manifest_id)
            assert manifest.helm_chart_version == "1.1.0" and HelmChartUpload.query.count() == 2
            old_id = HelmChartUpload.query.filter_by(chart_version="1.0.0").one().id

        html = client.get("/deployment-manifests/").get_data(as_text=True)
        assert "web 1.0.0 (" in html and "web 1.1.0 (" in html

        # Roll back: no new file, pick the older version.
        _edit(client, manifest_id, server_id, helm_chart_upload_id=str(old_id))
        with app.app_context():
            manifest = DeploymentManifest.query.get(manifest_id)
            assert manifest.helm_chart_version == "1.0.0" and manifest.helm_chart_upload_id == old_id

    def test_same_version_with_different_contents_is_rejected(self, perm_client, app, server_id):
        client = perm_client(*MANAGE)
        _create(client, server_id, make_chart("web", "1.0.0"))
        with app.app_context():
            manifest_id = DeploymentManifest.query.filter_by(name="web").one().id
        changed = make_chart("web", "1.0.0", {"web/values.yaml": "changed: true\n"})
        response = _edit(client, manifest_id, server_id, changed)
        assert "web 1.0.0 is already uploaded with different contents." in response.get_data(as_text=True)
        # Re-uploading the identical file is fine and adds nothing.
        _edit(client, manifest_id, server_id, make_chart("web", "1.0.0"))
        with app.app_context():
            assert HelmChartUpload.query.count() == 1

    def test_a_second_manifest_reuses_the_uploaded_chart(self, perm_client, app, server_id):
        client = perm_client(*MANAGE)
        chart = make_chart("web", "1.0.0")
        _create(client, server_id, chart)
        with app.app_context():
            upload_id = HelmChartUpload.query.one().id
        # Picked from the list, no file.
        client.post(
            "/deployment-manifests/create",
            data=_form("create-manifest-", server_id, name="web-2", helm_release_name="web-2",
                       helm_chart_upload_id=str(upload_id)),
            content_type="multipart/form-data", follow_redirects=True,
        )
        # The same file uploaded on a third manifest is stored once too.
        client.post(
            "/deployment-manifests/create",
            data=_form("create-manifest-", server_id, chart, name="web-3", helm_release_name="web-3"),
            content_type="multipart/form-data", follow_redirects=True,
        )
        with app.app_context():
            manifests = DeploymentManifest.query.order_by(DeploymentManifest.name).all()
            assert [m.name for m in manifests] == ["web", "web-2", "web-3"]
            assert {m.helm_chart_upload_id for m in manifests} == {upload_id}
            assert HelmChartUpload.query.count() == 1
            assert manifests[1].selected_chart_upload.data == chart

    def test_deleting_a_manifest_keeps_the_shared_chart(self, perm_client, app, server_id):
        client = perm_client(*MANAGE)
        _create(client, server_id, make_chart())
        with app.app_context():
            manifest_id = DeploymentManifest.query.filter_by(name="web").one().id
        client.post(f"/deployment-manifests/{manifest_id}/delete", follow_redirects=True)
        with app.app_context():
            assert DeploymentManifest.query.count() == 0 and HelmChartUpload.query.count() == 1


class TestDefaultValuesFromAnUpload:
    def test_from_a_picked_file(self, perm_client, monkeypatch):
        seen = {}
        chart = make_chart("web", "3.0.0")
        monkeypatch.setattr(manifest_routes, "show_values", lambda chart: seen.setdefault("chart", chart) and "a: 1\n")
        response = perm_client(*MANAGE).post(
            "/deployment-manifests/api/helm-default-values",
            data={"source": "upload", "chart_file": (io.BytesIO(chart), "web.tgz")},
            content_type="multipart/form-data",
        )
        assert response.json["ok"] is True
        assert seen["chart"].archive == chart and seen["chart"].label() == "web@3.0.0"

    def test_from_a_stored_chart(self, perm_client, app, server_id, monkeypatch):
        client = perm_client(*MANAGE)
        _create(client, server_id, make_chart("web", "1.0.0"))
        with app.app_context():
            upload_id = HelmChartUpload.query.one().id
        monkeypatch.setattr(manifest_routes, "show_values", lambda chart: f"from {chart.label()}")
        response = client.post(
            "/deployment-manifests/api/helm-default-values",
            data={"source": "upload", "upload_id": str(upload_id)},
        )
        assert response.json == {"ok": True, "values": "from web@1.0.0"}

    def test_bad_file_and_nothing_chosen_are_400s(self, perm_client):
        client = perm_client(*MANAGE)
        bad = client.post("/deployment-manifests/api/helm-default-values",
                          data={"source": "upload", "chart_file": (io.BytesIO(b"nope"), "x.tgz")},
                          content_type="multipart/form-data")
        assert bad.status_code == 400 and "isn't a .tgz" in bad.json["error"]
        nothing = client.post("/deployment-manifests/api/helm-default-values", data={"source": "upload"})
        assert nothing.status_code == 400


def test_deploy_passes_the_uploaded_archive_to_helm(app, server_id, monkeypatch):
    with app.app_context():
        manifest = DeploymentManifest(
            name="web", yaml_content="", source_type="helm", helm_chart_source="upload",
            helm_chart_name="web", helm_chart_version="1.0.0", helm_release_name="web", helm_namespace="apps",
            helm_chart_upload=HelmChartUpload(chart_name="web", chart_version="1.0.0", filename="web.tgz",
                                              sha256="x" * 64, size_bytes=3, data=b"tgz"),
        )
        manifest.target_servers = [DeploymentServer.query.get(server_id)]
        db.session.add(manifest)
        db.session.commit()
        run, _count = enqueue_deployment_run(manifests=[manifest], triggered_by=None)
        execution_id = DeploymentExecution.query.filter_by(run_id=run.id).one().id

    seen = {}

    def _fake_upgrade(self, chart, release, namespace, values, wait_timeout_seconds=None):
        seen["chart"] = chart
        return DeployResult(success=True, log="ok")

    monkeypatch.setattr(KubernetesProvider, "helm_upgrade", _fake_upgrade)
    _run_deployment(app, execution_id)

    assert seen["chart"].archive == b"tgz" and seen["chart"].label() == "web@1.0.0"
    with app.app_context():
        execution = DeploymentExecution.query.get(execution_id)
        assert execution.status == "success" and "from uploaded chart" in execution.log


def test_provider_installs_from_the_archive_file_without_version_flag(monkeypatch):
    import subprocess

    from app.services.deployment import kubernetes_provider

    calls = []

    def _fake_run(args, input=None, capture_output=None, text=None, env=None, timeout=None):
        if args[1] == "upgrade":
            with open(args[4], "rb") as archive_file:
                calls.append((args, archive_file.read()))
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(kubernetes_provider, "rollback_on_failure_flag", lambda: "--atomic")
    chart = HelmChart(repo="", name="web", version="1.0.0", archive=b"tgz-bytes")
    result = KubernetesProvider("kubeconfig").helm_upgrade(chart, "web", "apps", "")

    args, written = calls[0]
    assert result.success and written == b"tgz-bytes"
    assert args[4].endswith("chart.tgz") and "--version" not in args and "repo" not in args


def make_zip(files, junk=True):
    """A .zip as people make one by hand; `files` maps path -> text."""
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in files.items():
            archive.writestr(path, text)
        if junk:
            archive.writestr("__MACOSX/web/._Chart.yaml", "junk")
            archive.writestr("web/.DS_Store", "junk")
    return buffer.getvalue()


WEB_CHART = {
    "web/Chart.yaml": "apiVersion: v2\nname: web\nversion: 1.0.0\n",
    "web/values.yaml": "replicaCount: 1\n",
    "web/templates/deployment.yaml": "kind: Deployment\n",
}


class TestZipUpload:
    def _members(self, tgz):
        with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as archive:
            return sorted(archive.getnames())

    def test_a_zipped_chart_folder_becomes_a_chart_tgz(self):
        from app.services.deployment.helm import load_chart_upload

        tgz, info = load_chart_upload(make_zip(WEB_CHART))
        assert (info["name"], info["version"]) == ("web", "1.0.0")
        assert self._members(tgz) == ["web/Chart.yaml", "web/templates/deployment.yaml", "web/values.yaml"]

    def test_a_zip_of_the_folder_contents_gets_a_folder_named_after_the_chart(self):
        from app.services.deployment.helm import load_chart_upload

        flat = {path.removeprefix("web/"): text for path, text in WEB_CHART.items()}
        tgz, _info = load_chart_upload(make_zip(flat, junk=False))
        assert self._members(tgz) == ["web/Chart.yaml", "web/templates/deployment.yaml", "web/values.yaml"]

    def test_only_the_chart_folder_is_kept_with_its_subcharts(self):
        from app.services.deployment.helm import load_chart_upload

        files = {f"repo/{path}": text for path, text in WEB_CHART.items()}
        files["repo/README.md"] = "not part of the chart"
        files["repo/web/charts/redis/Chart.yaml"] = "apiVersion: v2\nname: redis\nversion: 1.0.0\n"
        tgz, _info = load_chart_upload(make_zip(files))
        assert "web/charts/redis/Chart.yaml" in self._members(tgz)
        assert not any("README" in name for name in self._members(tgz))

    def test_the_same_zip_always_gives_the_same_tgz(self):
        from app.services.deployment.helm import load_chart_upload

        assert load_chart_upload(make_zip(WEB_CHART))[1]["sha256"] == load_chart_upload(make_zip(WEB_CHART))[1]["sha256"]

    @pytest.mark.parametrize(
        "files, message",
        [
            ({"web/values.yaml": "a: 1\n"}, "No Chart.yaml"),
            ({"a/Chart.yaml": "name: a\nversion: 1\n", "b/Chart.yaml": "name: b\nversion: 1\n"}, "more than one chart"),
            ({"../evil/Chart.yaml": "name: a\nversion: 1\n"}, "unsafe path"),
        ],
    )
    def test_bad_zips_are_rejected_with_the_reason(self, files, message):
        from app.services.deployment.helm import load_chart_upload

        with pytest.raises(ChartArchiveError, match=message):
            load_chart_upload(make_zip(files, junk=False))

    def test_a_zip_bomb_is_rejected(self, monkeypatch):
        from app.services.deployment import helm

        monkeypatch.setattr(helm, "MAX_ZIP_UNPACKED_BYTES", 1000)
        with pytest.raises(ChartArchiveError, match="unpacks to more than"):
            helm.load_chart_upload(make_zip({**WEB_CHART, "web/big.txt": "x" * 5000}))

    def test_uploading_a_zip_through_the_form_stores_the_tgz(self, perm_client, app, server_id):
        client = perm_client(*MANAGE)
        client.post(
            "/deployment-manifests/create",
            data=_form("create-manifest-", server_id, make_zip(WEB_CHART), filename="web.zip"),
            content_type="multipart/form-data", follow_redirects=True,
        )
        with app.app_context():
            upload = DeploymentManifest.query.filter_by(name="web").one().selected_chart_upload
            assert upload.filename == "web.zip"
            assert read_chart_archive(upload.data)["version"] == "1.0.0"

        # The same zip again (same version, same contents) is accepted, not
        # refused as "already uploaded with different contents".
        with app.app_context():
            manifest_id = DeploymentManifest.query.filter_by(name="web").one().id
        response = _edit(client, manifest_id, server_id, make_zip(WEB_CHART))
        assert "different contents" not in response.get_data(as_text=True)
        with app.app_context():
            assert HelmChartUpload.query.count() == 1


class TestHelmChartsPage:
    def _upload(self, client, chart_bytes, filename="web-1.0.0.tgz"):
        return client.post(
            "/helm-charts/upload", data={"chart_file": (io.BytesIO(chart_bytes), filename)},
            content_type="multipart/form-data", follow_redirects=True,
        )

    def test_upload_lists_it_and_the_same_file_again_adds_nothing(self, perm_client, app):
        client = perm_client(*MANAGE)
        chart = make_chart("web", "1.0.0")
        assert "web 1.0.0 uploaded." in self._upload(client, chart).get_data(as_text=True)
        assert "already uploaded" in self._upload(client, chart).get_data(as_text=True)
        changed = self._upload(client, make_chart("web", "1.0.0", {"web/values.yaml": "x: 1\n"}))
        assert "already uploaded with different contents" in changed.get_data(as_text=True)
        bad = self._upload(client, b"not a chart")
        assert "isn&#39;t a .tgz or .zip file" in bad.get_data(as_text=True)
        with app.app_context():
            assert HelmChartUpload.query.count() == 1
        html = client.get("/helm-charts/").get_data(as_text=True)
        assert "web 1.0.0" in html and "No manifests" in html
        # The upload dialog's file field is a drop area around the real input.
        assert 'class="file-drop"' in html and 'data-max-bytes="10485760"' in html
        assert 'name="chart_file"' in html

    @staticmethod
    def _store(app, chart_bytes):
        from app.services.deployment.helm import add_chart_upload, load_chart_upload

        with app.app_context():
            data, info = load_chart_upload(chart_bytes)
            upload = add_chart_upload(data, info, "web-1.0.0.tgz")
            db.session.commit()
            return upload.id

    def test_download_gives_back_the_stored_tgz(self, perm_client, app):
        chart = make_chart("web", "1.0.0")
        chart_id = self._store(app, chart)
        response = perm_client("deployment_manifest.view").get(f"/helm-charts/{chart_id}/download")
        assert response.data == chart and "web-1.0.0.tgz" in response.headers["Content-Disposition"]

    def test_view_only_sees_no_upload_or_delete(self, perm_client, app):
        self._store(app, make_chart())
        client = perm_client("deployment_manifest.view")
        html = client.get("/helm-charts/").get_data(as_text=True)
        assert "Download" in html and "upload-chart-modal" not in html and "delete-chart-modal" not in html
        assert client.post("/helm-charts/upload").status_code == 403

    def test_delete_unlinks_manifests_and_fails_their_queued_deploys(self, perm_client, app, server_id):
        client = perm_client(*MANAGE)
        _create(client, server_id, make_chart())
        with app.app_context():
            manifest = DeploymentManifest.query.one()
            chart_id = manifest.helm_chart_upload_id
            run, _count = enqueue_deployment_run(manifests=[manifest], triggered_by=None)
            execution_id = DeploymentExecution.query.filter_by(run_id=run.id).one().id

        page = client.get("/helm-charts/").get_data(as_text=True)
        assert "1 manifest" in page and "Used by 1 manifest(s)" in page

        response = client.post(f"/helm-charts/{chart_id}/delete", follow_redirects=True)
        assert "1 manifest(s) need a new chart." in response.get_data(as_text=True)
        with app.app_context():
            manifest = DeploymentManifest.query.one()
            assert HelmChartUpload.query.count() == 0 and manifest.needs_chart
            execution = DeploymentExecution.query.get(execution_id)
            assert execution.status == "failed" and "was deleted" in execution.log
            with pytest.raises(Exception, match="needs a new chart"):
                HelmChart.for_manifest(manifest)
        manifests_page = client.get("/deployment-manifests/").get_data(as_text=True)
        assert "Needs a new chart" in manifests_page


class TestViewValues:
    def test_shows_the_charts_values_yaml(self, perm_client, app):
        chart_id = TestHelmChartsPage._store(app, make_chart("web", "1.0.0", {"web/values.yaml": "image:\n  tag: <latest>\n"}))
        client = perm_client("deployment_manifest.view")
        assert f"/helm-charts/{chart_id}/values" in client.get("/helm-charts/").get_data(as_text=True)
        html = client.get(f"/helm-charts/{chart_id}/values").get_data(as_text=True)
        assert "image:\n  tag: &lt;latest&gt;" in html

    def test_a_chart_without_values_or_references_says_so(self, perm_client, app):
        chart_id = TestHelmChartsPage._store(app, make_chart())
        html = perm_client("deployment_manifest.view").get(f"/helm-charts/{chart_id}/values").get_data(as_text=True)
        assert "its templates use no values" in html

    def test_without_values_yaml_lists_what_the_templates_use(self, perm_client, app):
        templates = {
            "web/templates/deployment.yaml": "image: {{ .Values.image.repo }}:{{ $.Values.image.tag }}\n"
                                             "replicas: {{ .Values.replicas }}\n",
            "web/templates/sub/svc.yaml": "port: {{ .Values.ports.web.target | default 80 }}\n",
            # A subchart's own values aren't this chart's.
            "web/charts/redis/templates/x.yaml": "{{ .Values.redisOnly }}\n",
        }
        chart_id = TestHelmChartsPage._store(app, make_chart(files=templates))
        html = perm_client("deployment_manifest.view").get(f"/helm-charts/{chart_id}/values").get_data(as_text=True)
        assert "These are the values its templates use" in html
        assert "image:\n  repo:\n  tag:\nports:\n  web:\n    target:\nreplicas:\n" in html
        assert "redisOnly" not in html
