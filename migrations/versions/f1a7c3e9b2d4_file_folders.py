"""file manager: folders for case and task files, longer file names

Revision ID: f1a7c3e9b2d4
Revises: e4a2b6c8d0f1
Create Date: 2026-12-02 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'f1a7c3e9b2d4'
down_revision = 'e4a2b6c8d0f1'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    insp = sa.inspect(conn)

    if not insp.has_table('file__folder'):
        op.create_table(
            'file__folder',
            sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column('uuid', sa.String(length=36), nullable=True),
            sa.Column('name', sa.String(length=255), nullable=False),
            sa.Column('parent_id', sa.Integer(), sa.ForeignKey('file__folder.id', ondelete='CASCADE'), nullable=True),
            sa.Column('case_id', sa.Integer(), sa.ForeignKey('case.id', ondelete='CASCADE'), nullable=True),
            sa.Column('task_id', sa.Integer(), sa.ForeignKey('task.id', ondelete='CASCADE'), nullable=True),
            sa.Column('creation_date', sa.DateTime(), nullable=True),
            sa.Column('created_by', sa.Integer(), nullable=True),
        )
        op.create_index('ix_file__folder_uuid', 'file__folder', ['uuid'], unique=True)
        op.create_index('ix_file__folder_parent_id', 'file__folder', ['parent_id'])
        op.create_index('ix_file__folder_case_id', 'file__folder', ['case_id'])
        op.create_index('ix_file__folder_task_id', 'file__folder', ['task_id'])
    else:
        print("Table 'file__folder' already exists")

    if insp.has_table('file'):
        columns = {col['name']: col for col in insp.get_columns('file')}
        with op.batch_alter_table('file', schema=None) as batch_op:
            if 'folder_id' not in columns:
                batch_op.add_column(sa.Column('folder_id', sa.Integer(), nullable=True))
                batch_op.create_index('ix_file_folder_id', ['folder_id'])
                batch_op.create_foreign_key('fk_file_folder_id', 'file__folder', ['folder_id'], ['id'], ondelete='SET NULL')
            # names were cut at 64 characters
            if 'name' in columns:
                batch_op.alter_column('name', existing_type=sa.String(length=64), type_=sa.String(length=255), existing_nullable=True)


def downgrade():
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if insp.has_table('file'):
        columns = [col['name'] for col in insp.get_columns('file')]
        with op.batch_alter_table('file', schema=None) as batch_op:
            if 'folder_id' in columns:
                batch_op.drop_constraint('fk_file_folder_id', type_='foreignkey')
                batch_op.drop_index('ix_file_folder_id')
                batch_op.drop_column('folder_id')
            batch_op.alter_column('name', existing_type=sa.String(length=255), type_=sa.String(length=64), existing_nullable=True)
    if insp.has_table('file__folder'):
        op.drop_table('file__folder')
