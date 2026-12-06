"""Portable personal data. Imports use the ledger's revision and validation rules."""
from __future__ import annotations

from copy import deepcopy
import csv
from datetime import date
from io import StringIO
import math
import re
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from app.core.auth import get_active_user
from app.modules.ai_journal.decisions import UserRecords
from app.modules.ai_journal.store import JournalStore
from app.modules.ledger_store import check_state, cloud_stamp, read_ledger, write_ledger
from app.modules.market_board.models import Segment
from app.modules.market_board.router import selection
from app.modules.trading_data import get_effective_watchlist


JSON_FORMAT = "us-stock-dca-user-export-v1"
CSV_FORMAT = "trades-csv-v1"
FIELDS = ("id", "date", "ticker", "action", "shares", "unitPrice", "amount", "note")
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,14}\Z")
NUMERIC_FIELDS = ("shares", "unitPrice", "amount")


def export_user_data_json() -> dict[str, Any]:
    user = get_active_user()
    notes = JournalStore().list_active_notes()
    return {
        "format": JSON_FORMAT,
        "exportedAt": cloud_stamp(),
        "user": {"id": user.id, "email": user.email},
        "tradingState": read_ledger()["state"],
        "watchlist": get_effective_watchlist(),
        "boardSelections": {segment.value: selection(segment) for segment in Segment},
        "journalNotes": [
            {key: row[key] for key in ("id", "body", "created_at", "updated_at", "journal_date") if key in row}
            for row in notes
        ],
        "userRecords": UserRecords().list(),
    }


def _as_csv_text(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


def export_user_trades_csv() -> str:
    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=FIELDS)
    writer.writeheader()
    for trade in read_ledger()["state"]["trades"]:
        writer.writerow({name: _as_csv_text(trade.get(name, "")) for name in FIELDS})
    return "\ufeff" + buffer.getvalue()


def _parse_trade_row(row: dict) -> dict:
    if None in row or any(row.get(field) is None for field in FIELDS):
        raise ValueError("Incomplete trade row")
    result = {key: row[key].strip() if key != "note" else row[key] for key in FIELDS}
    if not result["id"] or len(result["id"]) > 128 or not SYMBOL.fullmatch(result["ticker"]):
        raise ValueError("Invalid transaction ID or symbol")
    if date.fromisoformat(result["date"]).isoformat() != result["date"] or result["action"] not in ("买入", "卖出"):
        raise ValueError("Invalid date or action")
    for key in NUMERIC_FIELDS:
        value = float(result[key])
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Trade numeric fields must be finite and positive")
        result[key] = value
    return result


def _from_trades_csv(state: dict, text: str, mode: str) -> dict:
    if mode not in {"append", "replace"}:
        raise ValueError("Unknown import mode")
    reader = csv.DictReader(StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    if not reader.fieldnames or len(reader.fieldnames) != len(FIELDS) or set(reader.fieldnames) != set(FIELDS):
        raise ValueError("Unexpected trade columns")
    trades = [] if mode == "replace" else list(state["trades"])
    by_id = {row["id"]: row for row in trades}
    seen = set()
    for row in reader:
        trade = _parse_trade_row(row)
        key = trade["id"]
        if key in seen or (key in by_id and by_id[key] != trade):
            raise ValueError("Duplicate or conflicting transaction ID")
        seen.add(key)
        if key not in by_id:
            trades.append(trade)
    state["trades"] = trades
    state["stockPool"] = list(dict.fromkeys([*state["stockPool"], *(row["ticker"] for row in trades)]))
    return state


def import_user_data(payload: dict[str, Any]) -> dict[str, Any]:
    current = read_ledger()
    try:
        if payload["format"] == JSON_FORMAT:
            state = check_state(payload["tradingState"])
            if len({trade["id"] for trade in state["trades"]}) != len(state["trades"]):
                raise ValueError("Duplicate transaction ID")
        elif payload["format"] == CSV_FORMAT:
            state = _from_trades_csv(deepcopy(current["state"]), payload["csvText"], payload["mode"])
            check_state(state)
        else:
            raise ValueError("Unknown import format")
    except (ValueError, KeyError, TypeError, OverflowError, csv.Error, HTTPException):
        raise HTTPException(422, "无法导入账本，原有记录未修改。请检查文件格式及交易字段。") from None
    return write_ledger(state, current["revision"], uuid4().hex)
