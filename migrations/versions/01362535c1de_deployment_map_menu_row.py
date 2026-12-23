"""deployment map menu row

Revision ID: 01362535c1de
Revises: 766b58aec7d0
Create Date: 2026-12-23 18:33:05.169233

"""
import uuid

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '01362535c1de'
down_revision = '766b58aec7d0'
branch_labels = None
depends_on = None


ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><title>map</title><path d="M9 4 3 6v14l6-2 6 2 6-2V4l-6 2z"></path><path d="M9 4v14"></path><path d="M15 6v14"></path></svg>'


def upgrade():
    # First in the Deployment group. A fresh install has no menus yet:
    # seed_menu.py adds the row there.
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT count(*) FROM menus WHERE url IN ('/deployment-map', '/deployment-map/')")):
        return
    group = bind.scalar(sa.text(
        "SELECT parent_id FROM menus WHERE url IN ('/deployment-servers', '/deployment-servers/') "
        "AND parent_id IS NOT NULL LIMIT 1"
    ))
    if group is None:
        return
    bind.execute(sa.text('UPDATE menus SET "order" = "order" + 1 WHERE parent_id = :group'), {"group": group})
    menus = sa.table(
        "menus", sa.column("id", sa.UUID()), sa.column("parent_id", sa.UUID()), sa.column("label"), sa.column("url"),
        sa.column("icon"), sa.column("order"), sa.column("permission_code"), sa.column("show_in_navbar"),
        sa.column("show_in_sidebar"),
    )
    op.bulk_insert(menus, [{
        "id": uuid.uuid4(), "parent_id": group, "label": "Deployment Map", "url": "/deployment-map", "icon": ICON,
        "order": 0, "permission_code": "deployment_pod.view", "show_in_navbar": False, "show_in_sidebar": True,
    }])


def downgrade():
    op.execute("DELETE FROM menus WHERE url = '/deployment-map'")
