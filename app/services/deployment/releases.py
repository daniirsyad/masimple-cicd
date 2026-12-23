"""The Releases page's facts: an app's builds, which one each server runs, and
what moving a server to another one would change.

An "app" is a Version, a "release" one of its batches that built something.
What a server runs is read from what was deployed there (the image references
in DeploymentExecution.resolved_version_string), never from the manifest's
current settings.
"""
from dataclasses import dataclass, field

from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models import (
    BuildBatch,
    DeploymentExecution,
    DeploymentManifest,
    DeploymentManifestVersionBinding,
    DeploymentServer,
    ImageBuild,
    ImageBuildCommit,
    Version,
)
from app.services.deployment.resolver import resolve_manifest, short_version, version_parts
from app.services.deployment.worker import current_deployments_for

RELEASED_STATUSES = ("success", "partial_failure")


def app_choices():
    """Active Versions that were ever built, the latest built first."""
    return (
        Version.query.join(BuildBatch, BuildBatch.version_id == Version.id)
        .filter(Version.is_active)
        .group_by(Version.id)
        .order_by(db.func.max(BuildBatch.created_at).desc())
        .all()
    )


@dataclass
class Build:
    """A successful image build, without its log and file list."""
    id: object
    batch_id: object
    builder_id: object
    image_tag: str
    created_at: object
    version_id: object


@dataclass
class Part:
    """One placeholder of one manifest, running one of the app's builds on one server."""
    manifest: object
    server: object
    execution: object
    build: Build
    binding: object
    target: Build | None  # what an update would deploy: the pinned build or the newest


@dataclass
class Running:
    """One or more apps' builds and where they run."""
    builds: dict = field(default_factory=dict)  # builder id -> [Build], newest first
    parts: list = field(default_factory=list)

    def behind(self, part):
        """How many builds of the same Builder came after the one running."""
        ids = [build.id for build in self.builds.get(part.build.builder_id, [])]
        return ids.index(part.build.id) if part.build.id in ids else 0

    def as_of(self, builder_id, when):
        """The Builder's newest build made at or before `when`."""
        return next((b for b in self.builds.get(builder_id, []) if b.created_at <= when), None)


def _successful_builds(version_ids):
    # Dated by batch, so a batch's images count as one moment.
    # ponytail: reads every build of the app (6 small columns); add a limit if an app reaches many thousands.
    rows = (
        db.session.query(
            ImageBuild.id, ImageBuild.batch_id, ImageBuild.builder_id, ImageBuild.image_tag, BuildBatch.created_at,
            BuildBatch.version_id,
        )
        .join(BuildBatch, ImageBuild.batch_id == BuildBatch.id)
        .filter(BuildBatch.version_id.in_(version_ids), ImageBuild.status == "success", ImageBuild.image_tag.isnot(None))
        .order_by(BuildBatch.created_at.desc(), ImageBuild.created_at.desc())
    )
    return [Build(*row) for row in rows]


def what_runs(*version_ids):
    """Running for these apps. Same number of queries however many apps, manifests and servers."""
    builds = _successful_builds(version_ids)
    result = Running()
    for build in builds:
        if build.builder_id is not None:
            result.builds.setdefault(build.builder_id, []).append(build)
    by_tag = {build.image_tag: build for build in reversed(builds)}  # newest wins
    by_id = {build.id: build for build in builds}
    if not builds:
        return result

    manifests = {
        manifest.id: manifest
        for manifest in DeploymentManifest.query.options(
            selectinload(DeploymentManifest.target_servers).selectinload(DeploymentServer.allowed_roles),
            selectinload(DeploymentManifest.allowed_users),
        )
    }
    bindings = {
        (binding.manifest_id, binding.placeholder_key): binding
        for binding in DeploymentManifestVersionBinding.query.options(joinedload(DeploymentManifestVersionBinding.builder))
    }
    for (manifest_id, _server_id), execution in current_deployments_for(list(manifests)).items():
        if execution.run.action == "stop" or execution.server is None:
            continue
        for key, ref in version_parts(execution.resolved_version_string).items():
            build = by_tag.get(ref)
            if build is None:
                continue
            binding = bindings.get((manifest_id, key))
            target = None
            if binding is not None and manifests[manifest_id].is_active:
                if binding.pinned_image_build_id is not None:
                    target = by_id.get(binding.pinned_image_build_id)
                else:
                    target = next(iter(result.builds.get(binding.builder_id, [])), None)
            result.parts.append(
                Part(manifests[manifest_id], execution.server, execution, build, binding, target)
            )
    result.parts.sort(key=lambda part: (part.server.name, part.manifest.name))
    return result


def busy_manifest_ids():
    """Manifests with a deploy waiting or going."""
    return {
        manifest_id
        for (manifest_id,) in db.session.query(DeploymentExecution.manifest_id)
        .filter(DeploymentExecution.status.in_(("queued", "running")))
        .distinct()
    }


@dataclass
class Move:
    """What deploying these manifests would do, for its confirm dialog and for doing it."""
    servers: list  # names; a deploy always goes to every target server of its manifests
    starts_on: list  # "manifest on server" pairs where nothing runs now
    changes: list  # (label, server, from, to) for the app itself
    others: list  # the same for other placeholders and the Helm chart
    commits: list
    going_back: bool
    pins: dict  # binding -> build id to keep it on, None = follow the newest

    @property
    def changes_pins(self):
        return any(binding.pinned_image_build_id != build_id for binding, build_id in self.pins.items())


def plan_move(manifests, version_id, batch=None):
    """The Move that deploys `manifests`: as they are set up now (an update),
    or with the app's builds as they were at `batch`. An image that batch
    didn't build goes to its newest build from before it.

    Raises UnresolvedPlaceholderError if a manifest can't be deployed.
    """
    running = what_runs(version_id)
    current = current_deployments_for([manifest.id for manifest in manifests])
    bindings = (
        DeploymentManifestVersionBinding.query.filter(
            DeploymentManifestVersionBinding.manifest_id.in_([manifest.id for manifest in manifests])
        )
        .options(joinedload(DeploymentManifestVersionBinding.builder))
        .all()
    )
    pins, wanted, app_keys = {}, {}, {}
    for binding in bindings:
        builds = running.builds.get(binding.builder_id)
        if not builds:
            continue
        app_keys[(binding.manifest_id, binding.placeholder_key)] = binding.builder.name
        if batch is not None:
            build = running.as_of(binding.builder_id, batch.created_at)
            if build is not None:
                pins[binding] = None if build.id == builds[0].id else build.id
                wanted[(binding.manifest_id, binding.placeholder_key)] = build.image_tag

    by_tag = {build.image_tag: build for builds in running.builds.values() for build in builds}
    servers: set = set()
    crossed: set = set()  # builds between the old and the new one
    starts_on: list = []
    changes: list = []
    others: list = []
    older = newer = False
    for manifest in manifests:
        _yaml, resolved = resolve_manifest(manifest)
        for server in manifest.target_servers:
            servers.add(server.name)
            execution = current.get((manifest.id, server.id))
            live = execution is not None and execution.run.action != "stop"
            before = version_parts(execution.resolved_version_string) if live else {}
            if not live:
                starts_on.append(f"{manifest.name} on {server.name}")
            for key, latest in resolved.items():
                after = wanted.get((manifest.id, key), latest)
                if before.get(key) == after:
                    continue
                app_label = app_keys.get((manifest.id, key))
                row = (app_label or f"{manifest.name} {key}", server.name, short_version(before.get(key)), short_version(after))
                (changes if app_label else others).append(row)
                old, new = by_tag.get(before.get(key)), by_tag.get(after)
                if old and new and old.builder_id == new.builder_id:
                    low, high = sorted((old.created_at, new.created_at))
                    older, newer = older or new.created_at < old.created_at, newer or new.created_at > old.created_at
                    crossed.update(b.id for b in running.builds[new.builder_id] if low < b.created_at <= high)
    return Move(
        servers=sorted(servers),
        starts_on=starts_on,
        changes=changes,
        others=others,
        commits=distinct_commits(crossed),
        going_back=older and not newer,
        pins=pins,
    )


def distinct_commits(image_build_ids):
    """Commits of these builds, newest first; one made by several images counts once."""
    if not image_build_ids:
        return []
    commits = ImageBuildCommit.query.filter(ImageBuildCommit.image_build_id.in_(list(image_build_ids))).order_by(
        ImageBuildCommit.committed_at.desc()
    )
    return list({commit.sha: commit for commit in commits}.values())


def apply_pins(pins):
    """Sets each binding's build; the caller commits."""
    for binding, build_id in pins.items():
        binding.pinned_image_build_id = build_id
