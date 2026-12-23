from flask import render_template, request
from sqlalchemy.orm import joinedload, selectinload

from app.blueprints.images import images_bp
from app.blueprints.releases.routes import build_live
from app.models import BuildBatch, ImageBuild
from app.services.build.history import commit_ranges_for_images
from app.utils.decorators import permission_required

PER_PAGE = 20

BATCH_STATUS_CHOICES = ("queued", "running", "success", "partial_failure", "failed")


def _human_size(num_bytes):
    if not num_bytes:
        return "—"
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def _registry_link(image):
    if image.registry_name == "dockerhub" and image.image_tag:
        repository = image.image_tag.rsplit(":", 1)[0]
        return f"https://hub.docker.com/r/{repository}"
    return None


@images_bp.route("/")
@permission_required("image.view")
def list_images():
    query = BuildBatch.query

    status = request.args.get("status") or ""
    if status:
        query = query.filter(BuildBatch.status == status)

    page = request.args.get("page", 1, type=int)
    pagination = (
        query.options(selectinload(BuildBatch.documentation), joinedload(BuildBatch.requester))
        .order_by(BuildBatch.created_at.desc())
        .paginate(page=page, per_page=PER_PAGE, error_out=False)
    )

    # All of this page's images in one query (batch.image_builds is a
    # dynamic relationship: one query per batch otherwise).
    images = (
        ImageBuild.query.filter(ImageBuild.batch_id.in_([batch.id for batch in pagination.items]))
        .options(joinedload(ImageBuild.builder))
        .order_by(ImageBuild.created_at)
        .all()
        if pagination.items
        else []
    )
    images_by_batch = {batch.id: [] for batch in pagination.items}
    for image in images:
        images_by_batch[image.batch_id].append(image)
    human_sizes = {image.id: _human_size(image.image_size) for image in images}
    registry_links = {image.id: _registry_link(image) for image in images}
    commit_ranges = commit_ranges_for_images(images)

    return render_template(
        "images/list.html",
        live=build_live(),
        pagination=pagination,
        batches=pagination.items,
        images_by_batch=images_by_batch,
        selected_status=status,
        status_choices=BATCH_STATUS_CHOICES,
        human_sizes=human_sizes,
        registry_links=registry_links,
        commit_ranges=commit_ranges,
    )
