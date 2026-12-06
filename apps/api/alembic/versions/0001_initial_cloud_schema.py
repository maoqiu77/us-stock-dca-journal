"""Create the initial multi-user cloud schema."""
from alembic import context, op
from sqlalchemy import MetaData, Table, Column, ForeignKey, Index, UniqueConstraint

from app.core.db.models import CloudBase

revision = "0001_initial_cloud_schema"
down_revision = None
branch_labels = None
depends_on = None


LATER_TABLES = {"user_ai_providers", "user_ai_routing", "user_research_settings", "market_data_cache"}
STAGE3_QUANT_COLUMNS = {"estimated_calls", "actual_calls", "execution_generation", "lease_token", "lease_expires_at"}


def _metadata():
    metadata = MetaData()
    for table in CloudBase.metadata.sorted_tables:
        if table.name in LATER_TABLES:
            continue
        if table.name != "quant_analysis_runs":
            table.to_metadata(metadata)
            continue
        original = Table(table.name, metadata, *(
            Column(col.name, col.type, *(ForeignKey(fk.target_fullname) for fk in col.foreign_keys),
                   primary_key=col.primary_key, nullable=col.nullable,
                   server_default=col.server_default.arg if col.server_default is not None else None)
            for col in table.columns if col.name not in STAGE3_QUANT_COLUMNS
        ), UniqueConstraint("user_id", "ticker", "effective_date", "version"))
        for index in table.indexes:
            Index(index.name, *(original.c[col.name] for col in index.columns), unique=index.unique)
    return metadata


def upgrade():
    _metadata().create_all(op.get_bind(), checkfirst=not context.is_offline_mode())


def downgrade():
    _metadata().drop_all(op.get_bind(), checkfirst=not context.is_offline_mode())
