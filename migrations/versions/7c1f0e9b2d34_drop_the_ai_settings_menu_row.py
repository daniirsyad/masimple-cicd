"""drop the AI Settings menu row

Revision ID: 7c1f0e9b2d34
Revises: a8c3e2e0448d
Create Date: 2026-12-04 22:34:05.492233

"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '7c1f0e9b2d34'
down_revision = 'a8c3e2e0448d'
branch_labels = None
depends_on = None


def upgrade():
    # AI Settings became the AI tab of System Configuration; /ai-settings
    # only redirects there now. Its sidebar row has no children.
    op.execute("DELETE FROM menus WHERE url IN ('/ai-settings', '/ai-settings/')")


def downgrade():
    # The row isn't recreated: /ai-settings still redirects to the AI tab.
    pass
