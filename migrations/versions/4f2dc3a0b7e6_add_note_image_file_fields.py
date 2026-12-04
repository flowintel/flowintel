"""Add File fields for inline note images, drafts, retention, and listing."""

from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from alembic import op


revision = '4f2dc3a0b7e6'
down_revision = 'e4a2b6c8d0f1'
branch_labels = None
depends_on = None


def upgrade():
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('file')}
    columns = (
        sa.Column('is_note_image', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('note_draft_token_digest', sa.String(64), nullable=True),
        sa.Column('note_draft_expires_at', sa.DateTime(), nullable=True),
        sa.Column('note_image_previous_owner', sa.JSON(none_as_null=True), nullable=True),
        sa.Column('note_image_listed', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('note_image_source', sa.String(68), nullable=True),
    )
    for column in columns:
        if column.name not in existing:
            op.add_column('file', column)

    files = sa.table(
        'file',
        sa.column('is_note_image', sa.Boolean),
        sa.column('note_draft_token_digest'),
        sa.column('note_draft_expires_at', sa.DateTime),
    )
    # Give pre-upgrade drafts the full lease window from the time of the upgrade.
    expires_at = (datetime.now(timezone.utc) + timedelta(days=1)).replace(tzinfo=None)
    op.execute(
        files.update()
        .where(
            files.c.is_note_image.is_(True),
            files.c.note_draft_token_digest.is_not(None),
            files.c.note_draft_expires_at.is_(None),
        )
        .values(note_draft_expires_at=expires_at)
    )
    indexes = sa.inspect(op.get_bind()).get_indexes('file')
    if 'ix_file_note_draft_expires_at' not in {index['name'] for index in indexes}:
        op.create_index('ix_file_note_draft_expires_at', 'file', ['note_draft_expires_at'])


def downgrade():
    op.drop_index('ix_file_note_draft_expires_at', table_name='file')
    op.drop_column('file', 'note_image_source')
    op.drop_column('file', 'note_image_listed')
    op.drop_column('file', 'note_image_previous_owner')
    op.drop_column('file', 'note_draft_expires_at')
    op.drop_column('file', 'note_draft_token_digest')
    op.drop_column('file', 'is_note_image')
