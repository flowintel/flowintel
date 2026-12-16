"""Track the uploaded file used to create a MISP object."""

import sqlalchemy as sa
from alembic import op


revision = '1f804c6e2b9a'
down_revision = '2d9a1f70b6c4'
branch_labels = None
depends_on = None


def upgrade():
    table = 'case__misp__object'
    inspector = sa.inspect(op.get_bind())
    if 'source_file_uuid' not in {column['name'] for column in inspector.get_columns(table)}:
        op.add_column(table, sa.Column('source_file_uuid', sa.String(36), nullable=True))
    index = 'ix_case__misp__object_source_file_uuid'
    if index not in {entry['name'] for entry in inspector.get_indexes(table)}:
        op.create_index(index, table, ['source_file_uuid'], unique=True)


def downgrade():
    op.drop_index('ix_case__misp__object_source_file_uuid', table_name='case__misp__object')
    op.drop_column('case__misp__object', 'source_file_uuid')
