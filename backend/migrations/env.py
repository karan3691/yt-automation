from alembic import context
from app.db import Base, engine


def upgrade(connection):
    context.configure(
        connection=connection, target_metadata=Base.metadata, render_as_batch=True
    )
    with context.begin_transaction():
        context.run_migrations()


existing = context.config.attributes.get("connection")
if existing is not None:
    upgrade(existing)
else:
    with engine.connect() as connection:
        upgrade(connection)
