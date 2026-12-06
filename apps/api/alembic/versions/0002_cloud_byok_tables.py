"""Create tenant-owned BYOK and encrypted research settings tables."""
from alembic import context, op

from app.core.db.models import CloudBase

revision = "0002_cloud_byok_tables"
down_revision = "0001_initial_cloud_schema"
branch_labels = None
depends_on = None

_TABLES = [CloudBase.metadata.tables[name] for name in (
    "user_ai_providers", "user_ai_routing", "user_research_settings",
)]


def upgrade():
    CloudBase.metadata.create_all(op.get_bind(), tables=_TABLES, checkfirst=not context.is_offline_mode())


def downgrade():
    CloudBase.metadata.drop_all(op.get_bind(), tables=_TABLES, checkfirst=not context.is_offline_mode())
