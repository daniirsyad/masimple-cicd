"""Releases: which version each server runs, and moving it to another."""
import html
import re
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import (
    BuildBatch,
    Builder,
    DeploymentExecution,
    DeploymentManifest,
    DeploymentManifestVersionBinding,
    DeploymentRun,
    DeploymentServer,
    ImageBuild,
    ImageBuildCommit,
    Version,
    VersionType,
)
from app.services.deployment.releases import plan_move, what_runs

VIEW = ("image.view",)
MOVE = (*VIEW, "deployment.update", "deployment_manifest.manage", "deployment_server.manage")
START = datetime(2026, 1, 1)


def _text(response):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", response.get_data(as_text=True))).split())


class Shop:
    """An app with two images (api, web), and helpers to build and deploy it."""

    def __init__(self):
        version_type = VersionType(name="DEV")
        db.session.add(version_type)
        db.session.flush()
        self.version = Version(name="checkout", version_type_id=version_type.id)
        db.session.add(self.version)
        db.session.flush()
        self.api, self.web = (Builder(name=n, version_id=self.version.id) for n in ("api", "web"))
        db.session.add_all([self.api, self.web])
        db.session.flush()
        self.clock = START

    def build(self, number, *builders, status="success"):
        self.clock += timedelta(hours=1)
        batch = BuildBatch(
            version_id=self.version.id, bump_type="patch", status=status, created_at=self.clock,
            full_version_string=f"DEV.{number}.1" if number else None,
        )
        db.session.add(batch)
        db.session.flush()
        for builder in builders or (self.api,):
            image = ImageBuild(
                batch_id=batch.id, builder_id=builder.id, branch_used="main", status=status, created_at=self.clock,
                image_tag=f"shop/{builder.name}:DEV.{number}.1" if status == "success" else None,
                build_log="RUN x\nERROR: no space left\n\nBuild failed: docker exited with code 1",
            )
            db.session.add(image)
            db.session.flush()
            db.session.add(ImageBuildCommit(
                image_build_id=image.id, sha=f"{number}-{builder.name}", message=f"Change {number} {builder.name}\nmore",
                committed_at=self.clock,
            ))
        db.session.commit()
        return batch

    def manifest(self, name, *servers, builder=None):
        manifest = DeploymentManifest(name=name, yaml_content="image: {{SYS:VERSION}}", target_servers=list(servers))
        db.session.add(manifest)
        db.session.flush()
        db.session.add(DeploymentManifestVersionBinding(
            manifest_id=manifest.id, placeholder_key="default", builder_id=(builder or self.api).id
        ))
        db.session.commit()
        return manifest

    def deploy(self, manifest, server, number, name="api", action="deploy", status="success"):
        self.clock += timedelta(hours=1)
        run = DeploymentRun(action=action, status=status, created_at=self.clock)
        db.session.add(run)
        db.session.flush()
        db.session.add(DeploymentExecution(
            run_id=run.id, manifest_id=manifest.id, server_id=server.id, status=status, created_at=self.clock,
            resolved_version_string=f"default=shop/{name}:DEV.{number}.1",
        ))
        db.session.commit()


def _server(name):
    server = DeploymentServer(name=name, connection_type="kube")
    db.session.add(server)
    db.session.commit()
    return server


@pytest.fixture
def shop(app):
    """staging runs the newest (1.0.2), production is two behind (1.0.0); a manifest each."""
    with app.app_context():
        shop = Shop()
        staging, production = _server("staging"), _server("production")
        for number in ("1.0.0", "1.0.1", "1.0.2"):
            shop.build(number)
        shop.deploy(shop.manifest("api-staging", staging), staging, "1.0.2")
        shop.deploy(shop.manifest("api-production", production), production, "1.0.0")
        yield shop


def _id(name):
    return DeploymentManifest.query.filter_by(name=name).one().id


def _pin(name):
    db.session.expire_all()
    return DeploymentManifestVersionBinding.query.filter_by(manifest_id=_id(name)).one().pinned_image_build_id


def test_needs_permission(noperm_client):
    for path in ("/releases/", "/releases/status", "/releases/move"):
        assert noperm_client.get(path).status_code == 403


def test_empty(perm_client):
    assert "Nothing has been built yet" in _text(perm_client(*VIEW).get("/releases/"))


def test_shows_each_server_at_its_version(perm_client, shop):
    page = perm_client(*MOVE).get("/releases/").get_data(as_text=True)
    rows = page.split('<section class="rel ')[1:]
    assert [re.search(r">(1\.0\.\d)</b>", row).group(1) for row in rows] == ["1.0.2", "1.0.1", "1.0.0"]
    assert [re.findall(r'data-flag="(\w+)"', row) for row in rows] == [["staging"], [], ["production"]]
    assert "2 versions behind" in rows[2] and "Update to" in rows[2]
    assert "Update to" not in rows[0]


def test_viewer_gets_no_actions(perm_client, shop):
    page = perm_client(*VIEW).get("/releases/").get_data(as_text=True)
    assert "2 versions behind" in page
    assert "data-move " not in page and "release notes</a>" not in page


def test_stopped_and_failed_deploys_dont_count(shop):
    staging, production = (DeploymentServer.query.filter_by(name=n).one() for n in ("staging", "production"))
    shop.deploy(DeploymentManifest.query.get(_id("api-staging")), staging, "1.0.2", action="stop")
    shop.deploy(DeploymentManifest.query.get(_id("api-production")), production, "1.0.2", status="failed")
    running = what_runs(shop.version.id)
    assert [(p.server.name, p.build.image_tag) for p in running.parts] == [("production", "shop/api:DEV.1.0.0.1")]


def test_old_release_with_a_server_shows_beyond_the_first_page(perm_client, shop):
    for n in range(3, 30):
        shop.build(f"1.0.{n}")
    text = _text(perm_client(*VIEW).get("/releases/"))
    assert "7 versions in between" in text  # 20 shown (1.0.29 to 1.0.10), then 1.0.2 and 1.0.0
    assert "production" in text and "29 versions behind" in text


def test_failed_builds_are_told_not_listed(perm_client, shop):
    shop.build(None, status="failed")
    shop.build("1.0.3")
    shop.build(None, status="failed")
    shop.build(None, status="failed")
    text = _text(perm_client(*VIEW).get("/releases/"))
    assert "The last 2 builds failed" in text and "api: ERROR: no space left" in text
    assert "after 1 failed try" in text


def test_update_dialog_and_deploy(perm_client, shop):
    client = perm_client(*MOVE)
    query = {"app": shop.version.id, "manifest_ids": _id("api-production")}
    text = _text(client.get("/releases/move", query_string=query))
    assert "Update production to 1.0.2?" in text and "1.0.0 to 1.0.2" in text
    assert "2 commits will go live" in text and "Change 1.0.1 api" in text and "Change 1.0.0 api" not in text
    response = client.post("/releases/move", data=query)
    assert response.headers["Location"].endswith(f"/releases/?app={shop.version.id}")
    queued = DeploymentExecution.query.filter_by(status="queued").one()
    assert queued.manifest_id == _id("api-production")
    assert _pin("api-production") is None
    assert "Deploying..." in _text(client.get("/releases/"))


def test_go_back_pins_then_follow_newest_unpins(perm_client, shop):
    client = perm_client(*MOVE)
    batch = BuildBatch.query.filter_by(full_version_string="DEV.1.0.1.1").one()
    query = {"app": shop.version.id, "manifest_ids": _id("api-staging"), "batch": batch.id}
    text = _text(client.get("/releases/move", query_string=query))
    assert "Go back to 1.0.1 on staging?" in text and "1 commit will come off" in text and "stays on this version" in text
    client.post("/releases/move", data=query)
    assert _pin("api-staging") == batch.image_builds.one().id

    # The queued deploy finishes on the pinned build.
    execution = DeploymentExecution.query.filter_by(status="queued").one()
    execution.status = "success"
    execution.resolved_version_string = "default=shop/api:DEV.1.0.1.1"
    db.session.commit()
    text = _text(client.get("/releases/"))
    assert "Kept on 1.0.1" in text and "Follow the newest" in text

    client.post("/releases/follow", data={"app": shop.version.id, "manifest_ids": _id("api-staging")})
    assert _pin("api-staging") is None
    assert "1 version behind" in _text(client.get("/releases/"))


def test_moving_to_the_newest_removes_the_pin(shop):
    binding = DeploymentManifestVersionBinding.query.filter_by(manifest_id=_id("api-staging")).one()
    binding.pinned_image_build_id = ImageBuild.query.filter_by(image_tag="shop/api:DEV.1.0.0.1").one().id
    newest = BuildBatch.query.filter_by(full_version_string="DEV.1.0.2.1").one()
    move = plan_move([binding.manifest], shop.version.id, newest)
    assert move.pins == {binding: None} and move.changes_pins


def test_choosing_a_version_needs_manifest_manage(perm_client, shop):
    client = perm_client(*VIEW, "deployment.update", "deployment_server.manage")
    batch = BuildBatch.query.filter_by(full_version_string="DEV.1.0.1.1").one()
    data = {"app": shop.version.id, "manifest_ids": _id("api-staging")}
    assert client.post("/releases/move", data={**data, "batch": batch.id}).status_code == 403
    assert client.post("/releases/follow", data=data).status_code == 403
    assert _pin("api-staging") is None
    assert DeploymentExecution.query.filter_by(status="queued").count() == 0


def test_server_access_is_enforced(perm_client, shop):
    client = perm_client(*VIEW, "deployment.update")  # no role on any server
    assert client.post(
        "/releases/move", data={"app": shop.version.id, "manifest_ids": _id("api-production")}
    ).status_code == 403
    assert "Update to" not in _text(client.get("/releases/"))


def test_archived_manifest_is_refused_and_keeps_its_settings(perm_client, shop):
    manifest = DeploymentManifest.query.get(_id("api-staging"))
    manifest.is_active = False
    db.session.commit()
    batch = BuildBatch.query.filter_by(full_version_string="DEV.1.0.1.1").one()
    perm_client(*MOVE).post(
        "/releases/move", data={"app": shop.version.id, "manifest_ids": manifest.id, "batch": batch.id}
    )
    db.session.rollback()
    assert _pin("api-staging") is None and DeploymentExecution.query.filter_by(status="queued").count() == 0


def test_dialog_names_every_server_it_touches(perm_client, shop):
    # One manifest for both servers: a deploy goes to both.
    staging = DeploymentServer.query.filter_by(name="staging").one()
    manifest = DeploymentManifest.query.get(_id("api-production"))
    manifest.target_servers = [*manifest.target_servers, staging]
    db.session.commit()
    client = perm_client(*MOVE)
    text = _text(client.get("/releases/move", query_string={"app": shop.version.id, "manifest_ids": manifest.id}))
    assert "Update production and staging to 1.0.2?" in text
    assert "Not running now, and will be started: api-production on staging" in text
    assert "Also on staging" in _text(client.get("/releases/"))


def test_going_back_takes_each_image_as_it_was(app):
    # 1.0.1 only built web: going back to it keeps api on 1.0.0.
    with app.app_context():
        shop = Shop()
        server = _server("staging")
        shop.build("1.0.0", shop.api, shop.web)
        middle = shop.build("1.0.1", shop.web)
        shop.build("1.0.2", shop.api, shop.web)
        api, web = shop.manifest("api", server), shop.manifest("web", server, builder=shop.web)
        shop.deploy(api, server, "1.0.2")
        shop.deploy(web, server, "1.0.2", name="web")
        move = plan_move([api, web], shop.version.id, middle)
        assert sorted(move.changes) == [("api", "staging", "1.0.2", "1.0.0"), ("web", "staging", "1.0.2", "1.0.1")]
        assert move.going_back


def test_other_images_of_the_manifest_are_mentioned(app, perm_client):
    with app.app_context():
        shop = Shop()
        server = _server("staging")
        shop.build("1.0.0")
        other = Version(name="other", version_type_id=shop.version.version_type_id)
        db.session.add(other)
        db.session.flush()
        proxy = Builder(name="proxy", version_id=other.id)
        db.session.add(proxy)
        db.session.flush()
        batch = BuildBatch(version_id=other.id, bump_type="patch", status="success", created_at=START)
        db.session.add(batch)
        db.session.flush()
        db.session.add(ImageBuild(batch_id=batch.id, builder_id=proxy.id, branch_used="main", status="success", image_tag="shop/proxy:DEV.9.0.1.1"))
        manifest = shop.manifest("api", server)
        manifest.yaml_content += "\nimage: {{SYS:VERSION:proxy}}"
        db.session.add(DeploymentManifestVersionBinding(manifest_id=manifest.id, placeholder_key="proxy", builder_id=proxy.id))
        shop.deploy(manifest, server, "1.0.0")
        shop.build("1.0.1")
        move = plan_move([manifest], shop.version.id)
        assert [row[2:] for row in move.changes] == [("1.0.0", "1.0.1")]
        assert [row[2:] for row in move.others] == [(None, "9.0.1")]


def test_manifest_form_still_offers_an_old_pinned_build(app):
    from app.blueprints.deployment_manifests.routes import _builder_successful_builds

    with app.app_context():
        shop = Shop()
        first = shop.build("1.0.0").image_builds.one()
        for n in range(1, 25):
            shop.build(f"1.0.{n}")
        manifest = shop.manifest("api", _server("staging"))
        offered = lambda: {b["id"] for b in _builder_successful_builds()[str(shop.api.id)]}  # noqa: E731
        assert str(first.id) not in offered()
        manifest.version_bindings.one().pinned_image_build_id = first.id
        db.session.commit()
        assert str(first.id) in offered()


def test_build_log(perm_client, shop):
    image = ImageBuild.query.first()
    response = perm_client(*VIEW).get(f"/releases/builds/{image.id}/log")
    assert response.mimetype == "text/plain" and b"no space left" in response.data


def test_home_shows_what_runs_where(perm_client, shop):
    home = _text(perm_client(*MOVE).get("/"))
    assert "What's running App production staging checkout 1.0.0 2 behind 1.0.2" in home


def test_home_names_only_servers_the_viewer_may_see(perm_client, shop):
    page = perm_client(*VIEW).get("/").get_data(as_text=True)
    assert "What's running" not in page and "production" not in page


def test_home_says_when_a_version_is_kept(perm_client, shop):
    binding = DeploymentManifestVersionBinding.query.filter_by(manifest_id=_id("api-production")).one()
    binding.pinned_image_build_id = ImageBuild.query.filter_by(image_tag="shop/api:DEV.1.0.0.1").one().id
    db.session.commit()
    assert "1.0.0 kept here" in _text(perm_client(*MOVE).get("/"))
