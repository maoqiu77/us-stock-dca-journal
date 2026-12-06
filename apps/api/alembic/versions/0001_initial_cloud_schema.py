"""Create the initial multi-user cloud schema."""
from alembic import context, op

from app.core.db.models import CloudBase

revision = "0001_initial_cloud_schema"
down_revision = None
branch_labels = None
depends_on = None


BYOK_TABLES = {"user_ai_providers", "user_ai_routing", "user_research_settings"}

def _tables():
    return [table for table in CloudBase.metadata.sorted_tables if table.name not in BYOK_TABLES]


def upgrade() -> None:
    CloudBase.metadata.create_all(op.get_bind(), tables=_tables(), checkfirst=not context.is_offline_mode())


def downgrade() -> None:
    CloudBase.metadata.drop_all(op.get_bind(), tables=_tables(), checkfirst=not context.is_offline_mode())
