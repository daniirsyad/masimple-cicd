"""drop the YAML Generator menu row and permission

Revision ID: e115e4d7efdb
Revises: 7c1f0e9b2d34
Create Date: 2026-12-05 05:02:45.044312

"""
from alembic import op


# revision identifiers, used by Alembic.
revision = 'e115e4d7efdb'
down_revision = '7c1f0e9b2d34'
branch_labels = None
depends_on = None


def upgrade():
    # The YAML Generator page was removed. Its sidebar row has no children.
    op.execute("DELETE FROM menus WHERE url IN ('/yaml-generator', '/yaml-generator/')")
    op.execute(
        "DELETE FROM role_permissions WHERE permission_id IN "
        "(SELECT id FROM permissions WHERE code = 'yaml_generator.view')"
    )
    op.execute("DELETE FROM permissions WHERE code = 'yaml_generator.view'")


def downgrade():
    # Nothing to restore: the page no longer exists.
    pass
