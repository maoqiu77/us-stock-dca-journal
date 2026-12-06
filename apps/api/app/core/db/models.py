"""Schema for cloud databases. The existing local SQLite schema stays separate."""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, JSON, Uuid, func, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy import ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class CloudBase(DeclarativeBase):
    pass


class User(CloudBase):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), server_default="")
    display_name: Mapped[str] = mapped_column(String(200), server_default="")
    created_at: Mapped[str] = mapped_column(String(64))
    last_login_at: Mapped[str] = mapped_column(String(64))


class Owned:
    user_id: Mapped[str] = mapped_column(String(128), ForeignKey("users.id"), primary_key=True)


class Watchlist(Owned, CloudBase):
    __tablename__ = "watchlist"
    __table_args__ = (Index("ix_cloud_watchlist_order", "user_id", "sort_order"),)

    ticker: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    market: Mapped[str] = mapped_column(String(32))
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")


class AppState(Owned, CloudBase):
    __tablename__ = "app_state"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(String(64))


class LedgerRevision(Owned, CloudBase):
    __tablename__ = "ledger_revision"

    revision: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[str] = mapped_column(String(64))


class LedgerReceipt(Owned, CloudBase):
    __tablename__ = "ledger_receipts"

    operation_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_digest: Mapped[str] = mapped_column(String(128))
    response: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(64))


class QuantRun(Owned, CloudBase):
    __tablename__ = "quant_analysis_runs"
    __table_args__ = (
        Index("ix_cloud_quant_ticker_date", "user_id", "ticker", "effective_date", "created_at"),
        Index("ix_cloud_quant_signature", "user_id", "input_signature", "status", "created_at"),
        UniqueConstraint("user_id", "ticker", "effective_date", "version"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(64))
    asset_type: Mapped[str] = mapped_column(String(32), server_default="")
    requested_date: Mapped[str] = mapped_column(String(64))
    effective_date: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(32))
    analysts_json: Mapped[str] = mapped_column(Text)
    reflection_enabled: Mapped[int] = mapped_column(Integer, server_default="0")
    input_signature: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text, server_default="")
    simple_model: Mapped[str] = mapped_column(Text, server_default="")
    complex_model: Mapped[str] = mapped_column(Text, server_default="")
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32))
    current_stage: Mapped[str] = mapped_column(Text, server_default="")
    progress: Mapped[int] = mapped_column(Integer, server_default="0")
    error_code: Mapped[str] = mapped_column(Text, server_default="")
    error_message: Mapped[str] = mapped_column(Text, server_default="")
    final_result_json: Mapped[str] = mapped_column(Text, server_default="")
    reflection_status: Mapped[str] = mapped_column(String(32), server_default="disabled")
    reflection_json: Mapped[str] = mapped_column(Text, server_default="")
    created_at: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[str] = mapped_column(String(64), server_default="")
    completed_at: Mapped[str] = mapped_column(String(64), server_default="")
    updated_at: Mapped[str] = mapped_column(String(64))

    estimated_calls: Mapped[int] = mapped_column(Integer, server_default="0")
    actual_calls: Mapped[int] = mapped_column(Integer, server_default="0")
    execution_generation: Mapped[int] = mapped_column(Integer, server_default="1")
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[str | None] = mapped_column(String(64))


class QuantStep(Owned, CloudBase):
    __tablename__ = "quant_analysis_steps"
    __table_args__ = (ForeignKeyConstraint(["user_id", "run_id"], ["quant_analysis_runs.user_id", "quant_analysis_runs.id"], ondelete="CASCADE"),)

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    step_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(Text, server_default="")
    attempt: Mapped[int] = mapped_column(Integer, server_default="1")
    input_summary_json: Mapped[str] = mapped_column(Text, server_default="{}")
    output_json: Mapped[str] = mapped_column(Text, server_default="")
    data_sources_json: Mapped[str] = mapped_column(Text, server_default="[]")
    error_message: Mapped[str] = mapped_column(Text, server_default="")
    tokens_in: Mapped[int] = mapped_column(Integer, server_default="0")
    tokens_out: Mapped[int] = mapped_column(Integer, server_default="0")
    duration_ms: Mapped[int] = mapped_column(Integer, server_default="0")
    started_at: Mapped[str] = mapped_column(String(64), server_default="")
    completed_at: Mapped[str] = mapped_column(String(64), server_default="")


class JournalSnapshot(Owned, CloudBase):
    __tablename__ = "ai_journal_snapshots"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(String(128))
    model_fingerprint: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(64))


class JournalSession(Owned, CloudBase):
    __tablename__ = "ai_journal_sessions"
    __table_args__ = (Index("ix_cloud_session_date", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    task_type: Mapped[str] = mapped_column(String(64))
    instrument_key: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[str] = mapped_column(String(64))


class JournalTurn(Owned, CloudBase):
    __tablename__ = "ai_journal_turns"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "snapshot_id"], ["ai_journal_snapshots.user_id", "ai_journal_snapshots.id"]),
        ForeignKeyConstraint(["user_id", "session_id"], ["ai_journal_sessions.user_id", "ai_journal_sessions.id"]),
        UniqueConstraint("user_id", "snapshot_id"),
        UniqueConstraint("user_id", "idempotency_key"),
        Index("ix_cloud_turn_session_date", "user_id", "session_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64))
    snapshot_id: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32))
    answer: Mapped[str] = mapped_column(Text, server_default="")
    error_code: Mapped[str] = mapped_column(Text, server_default="")
    created_at: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[str] = mapped_column(String(64))


class JournalNote(Owned, CloudBase):
    __tablename__ = "ai_journal_notes"
    __table_args__ = (Index("ix_cloud_note_date", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[str] = mapped_column(String(64))
    deleted_at: Mapped[str | None] = mapped_column(String(64))


class JournalNoteDate(Owned, CloudBase):
    __tablename__ = "ai_journal_note_dates"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "note_id"], ["ai_journal_notes.user_id", "ai_journal_notes.id"]),
        Index("ix_cloud_note_journal_date", "user_id", "journal_date"),
    )

    note_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    journal_date: Mapped[str] = mapped_column(String(64))


class JournalNoteVersion(Owned, CloudBase):
    __tablename__ = "ai_journal_note_versions"
    __table_args__ = (ForeignKeyConstraint(["user_id", "note_id"], ["ai_journal_notes.user_id", "ai_journal_notes.id"]),)

    note_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[str] = mapped_column(String(64))
    journal_date: Mapped[str | None] = mapped_column(String(64))


class JournalQuantLink(Owned, CloudBase):
    __tablename__ = "ai_journal_quant_links"
    # The link remains visible when a report is removed.
    __table_args__ = (ForeignKeyConstraint(["user_id", "session_id"], ["ai_journal_sessions.user_id", "ai_journal_sessions.id"]),)

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64))
    question: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(64))


class JournalUserRecord(Owned, CloudBase):
    __tablename__ = "ai_journal_user_records"
    __table_args__ = (
        UniqueConstraint("user_id", "operation_id"),
        Index("ix_cloud_user_record_date", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    operation_id: Mapped[str] = mapped_column(String(100))
    request_digest: Mapped[str] = mapped_column(String(128))
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(64))


class JournalAgentRun(Owned, CloudBase):
    __tablename__ = "ai_journal_agent_runs"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "turn_id"], ["ai_journal_turns.user_id", "ai_journal_turns.id"]),
        ForeignKeyConstraint(["user_id", "snapshot_id"], ["ai_journal_snapshots.user_id", "ai_journal_snapshots.id"]),
        UniqueConstraint("user_id", "snapshot_id"),
        UniqueConstraint("user_id", "turn_id"),
        Index("ix_cloud_agent_queue", "status", "created_at"),
        Index("ix_cloud_agent_status", "user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    turn_id: Mapped[str] = mapped_column(String(64))
    snapshot_id: Mapped[str] = mapped_column(String(64))
    engine_version: Mapped[str] = mapped_column(String(32))
    model_fingerprint: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32))
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[str | None] = mapped_column(String(64))
    cancel_requested: Mapped[int] = mapped_column(Integer, server_default="0")
    result_json: Mapped[str | None] = mapped_column(Text)
    usage_json: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str] = mapped_column(Text, server_default="")
    created_at: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[str] = mapped_column(String(64))


class JournalAgentSource(Owned, CloudBase):
    __tablename__ = "ai_journal_agent_sources"
    __table_args__ = (ForeignKeyConstraint(["user_id", "run_id"], ["ai_journal_agent_runs.user_id", "ai_journal_agent_runs.id"]),)

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text)


class JournalAgentEvent(Owned, CloudBase):
    __tablename__ = "ai_journal_agent_events"
    __table_args__ = (ForeignKeyConstraint(["user_id", "run_id"], ["ai_journal_agent_runs.user_id", "ai_journal_agent_runs.id"]),)

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(64))


class JournalAgentCapability(Owned, CloudBase):
    __tablename__ = "ai_journal_agent_capabilities"

    model_fingerprint: Mapped[str] = mapped_column(String(128), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(String(64))


class BoardInstrument(CloudBase):
    __tablename__ = "board_instruments"

    key: Mapped[str] = mapped_column(String(256), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)


class BoardSelection(Owned, CloudBase):
    __tablename__ = "board_selections"

    segment: Mapped[str] = mapped_column(String(32), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, server_default="0")
    initialized: Mapped[int] = mapped_column(Integer, server_default="0")


class BoardSelectionItem(Owned, CloudBase):
    __tablename__ = "board_selection_items"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "segment"], ["board_selections.user_id", "board_selections.segment"]),
        Index("ix_cloud_board_order", "user_id", "segment", "sort_order"),
    )

    segment: Mapped[str] = mapped_column(String(32), primary_key=True)
    instrument_key: Mapped[str] = mapped_column(String(256), ForeignKey("board_instruments.key"), primary_key=True)
    sort_order: Mapped[int] = mapped_column(Integer)


class BoardCache(CloudBase):
    __tablename__ = "board_cache"

    cache_key: Mapped[str] = mapped_column(String(512), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[str] = mapped_column(String(64))
    retain_until: Mapped[str] = mapped_column(String(64))


class BoardPremium(CloudBase):
    __tablename__ = "board_premiums"

    instrument_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    basis: Mapped[str] = mapped_column(String(128), primary_key=True)
    trade_date: Mapped[str] = mapped_column(String(64), primary_key=True)
    premium: Mapped[str] = mapped_column(String(64))
    is_final: Mapped[int] = mapped_column(Integer, server_default="0")


class UserAiProvider(Owned, CloudBase):
    __tablename__ = "user_ai_providers"
    __table_args__ = (Index("idx_user_ai_providers_user", "user_id"),)

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(100))
    preset_vendor: Mapped[str] = mapped_column(String(50))
    api_format: Mapped[str] = mapped_column(String(32))
    base_url: Mapped[str] = mapped_column(String(512))
    api_key_encrypted: Mapped[str] = mapped_column(Text)
    api_key_mask: Mapped[str] = mapped_column(String(32))
    default_model: Mapped[str] = mapped_column(String(128))
    available_models: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), server_default="[]")
    capabilities: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), server_default="{}")
    max_concurrency: Mapped[int] = mapped_column(Integer, server_default="3")
    key_version: Mapped[int] = mapped_column(Integer, server_default="1")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserAiRouting(Owned, CloudBase):
    __tablename__ = "user_ai_routing"
    __table_args__ = tuple(
        ForeignKeyConstraint(["user_id", f"{slot}_provider_id"], ["user_ai_providers.user_id", "user_ai_providers.id"],
                             name=f"fk_routing_{slot}_provider")
        for slot in ("chat", "vision", "quant", "quant_fast")
    )

    chat_provider_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    vision_provider_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    quant_provider_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    quant_fast_provider_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    chat_model: Mapped[str | None] = mapped_column(String(128))
    vision_model: Mapped[str | None] = mapped_column(String(128))
    quant_model: Mapped[str | None] = mapped_column(String(128))
    quant_fast_model: Mapped[str | None] = mapped_column(String(128))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserResearchSetting(Owned, CloudBase):
    __tablename__ = "user_research_settings"

    fred_api_key_encrypted: Mapped[str] = mapped_column(Text, server_default="")
    fred_api_key_mask: Mapped[str] = mapped_column(String(32), server_default="")
    key_version: Mapped[int] = mapped_column(Integer, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MarketDataCache(CloudBase):
    __tablename__ = "market_data_cache"

    cache_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(String(64))
    retain_until: Mapped[str] = mapped_column(String(64))
