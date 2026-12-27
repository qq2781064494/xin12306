"""通过进程已验证的连接运行迁移，不在 alembic.ini 复制数据库凭据。"""

from alembic import context

connection = context.config.attributes["connection"]
context.configure(connection=connection, version_table="agent_schema_version")
with context.begin_transaction():
    context.run_migrations()
