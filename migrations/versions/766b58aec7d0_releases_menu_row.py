"""releases menu row

Revision ID: 766b58aec7d0
Revises: 856f8891353c
Create Date: 2026-12-23 17:44:46.469146

"""
import uuid

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '766b58aec7d0'
down_revision = '856f8891353c'
branch_labels = None
depends_on = None


ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><title>releases</title><path d="M12 2v5"></path><path d="M12 13v3"></path><circle cx="12" cy="10" r="3"></circle><circle cx="12" cy="19" r="3"></circle></svg>'


def upgrade():
    # Releases took over from the Images and Documentation lists, which stay
    # as pages it links to. A fresh install has no menus yet: seed_menu.py
    # adds the row there.
    bind = op.get_bind()
    if not bind.scalar(sa.text("SELECT count(*) FROM menus")):
        return
    if not bind.scalar(sa.text("SELECT count(*) FROM menus WHERE url IN ('/releases', '/releases/')")):
        # Right after Workflows, or first if there is none.
        after = bind.scalar(sa.text('SELECT max("order") FROM menus WHERE url IN (\'/workflows\', \'/workflows/\') AND parent_id IS NULL'))
        place = (after if after is not None else 0) + 1
        bind.execute(sa.text('UPDATE menus SET "order" = "order" + 1 WHERE parent_id IS NULL AND "order" >= :place'), {"place": place})
        menus = sa.table(
            "menus", sa.column("id", sa.UUID()), sa.column("label"), sa.column("url"), sa.column("icon"),
            sa.column("order"), sa.column("permission_code"), sa.column("show_in_navbar"), sa.column("show_in_sidebar"),
        )
        op.bulk_insert(menus, [{
            "id": uuid.uuid4(), "label": "Releases", "url": "/releases", "icon": ICON, "order": place,
            "permission_code": "image.view", "show_in_navbar": False, "show_in_sidebar": True,
        }])
    op.execute("DELETE FROM menus WHERE url IN ('/images', '/images/')")
    # Releases needs image.view. Where a role can only open Documentation,
    # its row stays, or those people would lose their way in.
    op.execute("""
        DELETE FROM menus WHERE url IN ('/documentation', '/documentation/') AND NOT EXISTS (
            SELECT 1 FROM role_permissions rp JOIN permissions p ON p.id = rp.permission_id
            WHERE p.code = 'documentation.edit' AND rp.role_id NOT IN (
                SELECT rp2.role_id FROM role_permissions rp2 JOIN permissions p2 ON p2.id = rp2.permission_id
                WHERE p2.code = 'image.view'
            )
        )
    """)


def downgrade():
    # The Images and Documentation rows aren't recreated: add them on Menus.
    op.execute("DELETE FROM menus WHERE url = '/releases'")
