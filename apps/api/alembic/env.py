"""Configure Alembic for an explicitly named cloud database."""
import os

from alembic import context

from app.core.db.engine import get_engine
from app.core.db.models import CloudBase


database_url = os.getenv("DATABASE_URL", "").strip()
if not database_url:
    raise RuntimeError("Set DATABASE_URL to the cloud database before running Alembic")

if context.is_offline_mode():
    context.configure(url=database_url, target_metadata=CloudBase.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    with get_engine(database_url).connect() as connection:
        context.configure(connection=connection, target_metadata=CloudBase.metadata)
        with context.begin_transaction():
            context.run_migrations()
