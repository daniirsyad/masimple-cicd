"""shared helm chart uploads

Revision ID: 29067489de1e
Revises: eaaeda97f5e7
Create Date: 2026-12-02 10:52:02.889303

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '29067489de1e'
down_revision = 'eaaeda97f5e7'
branch_labels = None
depends_on = None


KEEP_ONE_PER_FILE = """
    SELECT DISTINCT ON (sha256) id, sha256 FROM helm_chart_uploads ORDER BY sha256, uploaded_at, id
"""


def upgrade():
    """Uploaded charts become one shared library: each manifest points at the
    upload it deploys (it used to be found by manifest_id + version), and the
    same file uploaded to several manifests is kept once."""
    with op.batch_alter_table('deployment_manifests', schema=None) as batch_op:
        batch_op.add_column(sa.Column('helm_chart_upload_id', sa.UUID(), nullable=True))
        batch_op.create_index(batch_op.f('ix_deployment_manifests_helm_chart_upload_id'), ['helm_chart_upload_id'], unique=False)
        batch_op.create_foreign_key('deployment_manifests_helm_chart_upload_id_fkey', 'helm_chart_uploads', ['helm_chart_upload_id'], ['id'])

    op.execute("""
        UPDATE deployment_manifests m SET helm_chart_upload_id = u.id
        FROM helm_chart_uploads u
        WHERE m.helm_chart_source = 'upload' AND u.manifest_id = m.id AND u.chart_version = m.helm_chart_version
    """)
    op.execute(f"""
        UPDATE deployment_manifests m SET helm_chart_upload_id = keep.id
        FROM helm_chart_uploads dup JOIN ({KEEP_ONE_PER_FILE}) keep ON keep.sha256 = dup.sha256
        WHERE m.helm_chart_upload_id = dup.id AND dup.id <> keep.id
    """)
    op.execute(f"""
        DELETE FROM helm_chart_uploads u USING ({KEEP_ONE_PER_FILE}) keep
        WHERE u.sha256 = keep.sha256 AND u.id <> keep.id
    """)

    with op.batch_alter_table('helm_chart_uploads', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_helm_chart_uploads_manifest_id'))
        batch_op.drop_constraint(batch_op.f('uq_helm_chart_upload_version'), type_='unique')
        batch_op.create_index(batch_op.f('ix_helm_chart_uploads_chart_name'), ['chart_name'], unique=False)
        batch_op.create_unique_constraint('helm_chart_uploads_sha256_key', ['sha256'])
        batch_op.drop_constraint(batch_op.f('helm_chart_uploads_manifest_id_fkey'), type_='foreignkey')
        batch_op.drop_column('manifest_id')


def downgrade():
    """Back to one copy per manifest; charts no manifest uses are dropped."""
    with op.batch_alter_table('helm_chart_uploads', schema=None) as batch_op:
        batch_op.drop_constraint('helm_chart_uploads_sha256_key', type_='unique')
        batch_op.drop_index(batch_op.f('ix_helm_chart_uploads_chart_name'))
        batch_op.add_column(sa.Column('manifest_id', sa.UUID(), autoincrement=False, nullable=True))

    op.execute("""
        INSERT INTO helm_chart_uploads
            (id, manifest_id, chart_name, chart_version, filename, sha256, size_bytes, data, uploaded_at)
        SELECT gen_random_uuid(), m.id, u.chart_name, u.chart_version, u.filename, u.sha256, u.size_bytes, u.data,
               u.uploaded_at
        FROM deployment_manifests m JOIN helm_chart_uploads u ON u.id = m.helm_chart_upload_id
    """)
    op.execute("UPDATE deployment_manifests SET helm_chart_upload_id = NULL")
    op.execute("DELETE FROM helm_chart_uploads WHERE manifest_id IS NULL")

    with op.batch_alter_table('helm_chart_uploads', schema=None) as batch_op:
        batch_op.alter_column('manifest_id', nullable=False)
        batch_op.create_foreign_key(batch_op.f('helm_chart_uploads_manifest_id_fkey'), 'deployment_manifests', ['manifest_id'], ['id'])
        batch_op.create_unique_constraint(batch_op.f('uq_helm_chart_upload_version'), ['manifest_id', 'chart_version'])
        batch_op.create_index(batch_op.f('ix_helm_chart_uploads_manifest_id'), ['manifest_id'], unique=False)

    with op.batch_alter_table('deployment_manifests', schema=None) as batch_op:
        batch_op.drop_constraint('deployment_manifests_helm_chart_upload_id_fkey', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_deployment_manifests_helm_chart_upload_id'))
        batch_op.drop_column('helm_chart_upload_id')
