"""add the deployment.check permission

Revision ID: 2cd5ac5a3b4b
Revises: 427f87ac40a5
Create Date: 2026-12-05 06:07:25.255752

"""
import uuid

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = '2cd5ac5a3b4b'
down_revision = '427f87ac40a5'
branch_labels = None
depends_on = None


def upgrade():
    # seed_admin.py only runs on a fresh install (the /setup page), so an
    # existing one gets the new permission here, granted to the system
    # (Super Admin) role the seed would have given it to.
    conn = op.get_bind()
    permission_id = conn.execute(sa.text("SELECT id FROM permissions WHERE code = 'deployment.check'")).scalar()
    if permission_id is None:
        permission_id = uuid.uuid4()
        conn.execute(
            sa.text("INSERT INTO permissions (id, code, description) VALUES (:id, 'deployment.check', :description)"),
            {"id": permission_id, "description": "Check whether deployed apps' pods are running (read-only)"},
        )
    conn.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT id, :permission_id FROM roles WHERE is_system "
            "AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = roles.id "
            "AND rp.permission_id = :permission_id)"
        ),
        {"permission_id": permission_id},
    )


def downgrade():
    op.execute(
        "DELETE FROM role_permissions WHERE permission_id IN "
        "(SELECT id FROM permissions WHERE code = 'deployment.check')"
    )
    op.execute("DELETE FROM permissions WHERE code = 'deployment.check'")
