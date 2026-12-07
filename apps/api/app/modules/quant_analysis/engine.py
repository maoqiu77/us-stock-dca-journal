from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any


ANALYST_ORDER = ("technical", "fundamentals", "news", "social", "macro")
ANALYSIS_PIPELINE_VERSION = "quant-analysis-v6-tradingagents-kernel"


def build_input_signature(
    *,
    ticker: str,
    effective_date: str,
    mode: str,
    analysts: list[str],
    model: str = "",
    simple_model: str = "",
    complex_model: str = "",
) -> str:
    payload = {
        "pipelineVersion": ANALYSIS_PIPELINE_VERSION,
        "ticker": ticker.upper(),
        "effectiveDate": effective_date,
        "mode": mode,
        "analysts": sorted(set(analysts)),
        "simpleModel": simple_model or model,
        "complexModel": complex_model or model,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_stage_plan(mode: str, analysts: list[str]) -> list[dict[str, Any]]:
    selected = set(analysts)
    steps: list[dict[str, Any]] = []
    sequence = 1

    def append(step_key: str, role: str, round_number: int | None = None) -> None:
        nonlocal sequence
        step: dict[str, Any] = {
            "stepKey": step_key,
            "role": role,
            "sequence": sequence,
        }
        if round_number is not None:
            step["round"] = round_number
        steps.append(step)
        sequence += 1

    for analyst in ANALYST_ORDER:
        if analyst in selected:
            append(f"analyst:{analyst}", f"analyst_{analyst}")

    rounds = 3 if mode == "deep" else 1
    for round_number in range(1, rounds + 1):
        append(f"debate:bull:{round_number}", "bull", round_number)
        append(f"debate:bear:{round_number}", "bear", round_number)
    append("research-manager", "research_manager")
    append("trader", "trader")
    for round_number in range(1, rounds + 1):
        append(f"risk:aggressive:{round_number}", "risk_aggressive", round_number)
        append(f"risk:neutral:{round_number}", "risk_neutral", round_number)
        append(f"risk:conservative:{round_number}", "risk_conservative", round_number)
    append("portfolio-manager", "portfolio_manager")
    return steps


def coerce_optional_float(value: Any) -> float | None:
    if isinstance(value, str):
        value = value.strip().lstrip("$€£¥").strip()
        if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", value):
            return None
        value = value.replace(",", "")
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return (round(number, 4) or None) if math.isfinite(number) and number > 0 else None


def _reject_constant(value: str) -> None:
    raise ValueError("AI response contains a non-finite number")


def parse_structured_response(content: str) -> dict[str, Any]:
    stripped = content.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines.pop()
        stripped = "\n".join(lines).strip()
    decoder = json.JSONDecoder(parse_constant=_reject_constant)
    try:
        parsed = decoder.decode(stripped)
    except json.JSONDecodeError:
        # raw_decode finds the balanced end and respects braces inside strings.
        # Never reinterpret a malformed array or a truncated object as a valid nested object.
        if stripped.startswith("[") or "{" not in stripped:
            raise
        start = stripped.index("{")
        parsed, end = decoder.raw_decode(stripped[start:])
        trailing = stripped[start + end:]
        if "{" in trailing or "}" in trailing:
            raise ValueError("AI response contains more than one object")
    if not isinstance(parsed, dict):
        raise ValueError("AI response must be a JSON object")
    return parsed
