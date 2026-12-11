"""Store chatbot case context, retry keys, and answer sources."""

import sqlalchemy as sa
from alembic import op


revision = '2d9a1f70b6c4'
down_revision = '4f2dc3a0b7e6'
branch_labels = None
depends_on = None


_COLUMNS = {
    'chat_conversation': {
        'case_id': sa.Integer(),
        'generation_deadline': sa.Integer(),
    },
    'chat_message': {
        'client_message_id': sa.String(32),
        'reply_to_id': sa.Integer(),
        'sources': sa.JSON(none_as_null=True),
    },
}
_MESSAGE_INDEXES = {
    'ix_chat_message_client_message_id': 'client_message_id',
    'ix_chat_message_reply_to_id': 'reply_to_id',
}


def _existing_message_indexes(inspector):
    indexes = {index['name']: index for index in inspector.get_indexes('chat_message')}
    existing = set()
    for name, column in _MESSAGE_INDEXES.items():
        index = indexes.get(name)
        if index is None:
            continue
        partial = any(key.endswith('_where') and value is not None
                      for key, value in index.get('dialect_options', {}).items())
        if not index['unique'] or index['column_names'] != [column] or partial:
            raise RuntimeError(f'Existing index {name} must be an unfiltered unique index on chat_message.{column}.')
        existing.add(name)
    return existing


def _check_duplicate_keys(bind, column):
    messages = sa.table('chat_message', sa.column(column))
    key = messages.c[column]
    duplicate = (sa.select(key).where(key.is_not(None)).group_by(key)
                 .having(sa.func.count() > 1).limit(1))
    if bind.execute(duplicate).first() is not None:
        raise RuntimeError(f'Cannot add the unique index on chat_message.{column} because duplicate values exist.')


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    missing = [table for table in _COLUMNS if not inspector.has_table(table)]
    if missing:
        raise RuntimeError(f'Cannot upgrade the chatbot schema. Missing tables: {", ".join(missing)}.')

    existing_columns = {table: {column['name']: column for column in inspector.get_columns(table)}
                        for table in _COLUMNS}
    existing_indexes = _existing_message_indexes(inspector)
    for table, columns in _COLUMNS.items():
        for column in columns:
            existing = existing_columns[table].get(column)
            if existing is not None and not existing['nullable']:
                raise RuntimeError(f'Existing column {table}.{column} must allow NULL values.')
    for name, column in _MESSAGE_INDEXES.items():
        if name not in existing_indexes and column in existing_columns['chat_message']:
            _check_duplicate_keys(bind, column)

    for table, columns in _COLUMNS.items():
        for column, column_type in columns.items():
            if column not in existing_columns[table]:
                op.add_column(table, sa.Column(column, column_type, nullable=True))
    for name, column in _MESSAGE_INDEXES.items():
        if name not in existing_indexes:
            op.create_index(name, 'chat_message', [column], unique=True)


def downgrade():
    inspector = sa.inspect(op.get_bind())
    for table, columns in reversed(_COLUMNS.items()):
        if not inspector.has_table(table):
            continue
        existing = {column['name'] for column in inspector.get_columns(table)}
        to_drop = [column for column in reversed(columns) if column in existing]
        if not to_drop:
            continue
        if table == 'chat_message':
            for name in sorted(_existing_message_indexes(inspector)):
                op.drop_index(name, table_name=table)
        # Drop columns in place to keep SQLite's message-to-conversation foreign key intact.
        for column in to_drop:
            op.drop_column(table, column)
