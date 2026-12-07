from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from math import isfinite
from typing import Any

from fastapi import HTTPException

from app.core.database import use_cloud_db
from app.modules.ai_settings import (
    OpenAICompatibleRequestError,
    call_openai_compatible_completion,
    load_ai_settings,
)
from app.modules.quant_analysis.engine import (
    ANALYSIS_PIPELINE_VERSION, build_stage_plan, coerce_optional_float, parse_structured_response,
)
from app.modules.quant_analysis.queue import clear_cancel_flag, has_cancel_flag
from app.modules.quant_analysis.sources import collect_analysis_sources, evidence_for_ai
from app.modules.quant_analysis.store import (
    LeaseRevokedError,
    RunCanceledError,
    export_analysis_run,
    fenced_heartbeat_or_check,
    fenced_update_analysis_run,
    fenced_upsert_analysis_step,
    finish_canceled_analysis_run,
    get_analysis_run,
    update_analysis_run,
    upsert_analysis_step,
    utc_timestamp,
)


TERMINAL_STEP_STATUSES = {"completed", "disabled", "sample", "unavailable"}
FINAL_RATINGS = {"买入", "增持", "持有", "减持", "卖出"}
ROLE_LABELS = {
    "analyst_technical": "技术分析师",
    "analyst_fundamentals": "基本面与 ETF 结构分析师",
    "analyst_news": "新闻分析师",
    "analyst_social": "社交情绪分析师",
    "analyst_macro": "宏观事件分析师",
    "bull": "多头研究员",
    "bear": "空头研究员",
    "research_manager": "研究经理",
    "trader": "交易方案研究员",
    "risk_aggressive": "进取风险研究员",
    "risk_neutral": "中性风险研究员",
    "risk_conservative": "保守风险研究员",
    "portfolio_manager": "组合研究经理",
}
COMPLEX_ROLES = frozenset({"research_manager", "portfolio_manager"})
QUANT_AI_MAX_OUTPUT_TOKENS = 8192


def execute_analysis_run(
    run_id: str,
    *,
    execution_generation: int | None = None,
    lease_token: str | None = None,
    lease_seconds: int = 300,
) -> dict[str, Any]:
    cloud_mode = use_cloud_db()
    if cloud_mode and (execution_generation is None or not lease_token):
        raise LeaseRevokedError("Cloud execution requires execution_generation and lease_token")

    def check_lease() -> dict[str, Any]:
        if cloud_mode:
            # Mirror Redis flag as a fast hint, while DB state remains authoritative.
            _ = has_cancel_flag(run_id, execution_generation)  # type: ignore[arg-type]
            return fenced_heartbeat_or_check(
                run_id,
                execution_generation=execution_generation,  # type: ignore[arg-type]
                lease_token=lease_token,  # type: ignore[arg-type]
                lease_seconds=lease_seconds,
            )
        return get_analysis_run(run_id)

    def write_run(*, clear_lease: bool = False, increment_actual_calls: int = 0, **patch: Any) -> dict[str, Any]:
        if cloud_mode:
            return fenced_update_analysis_run(
                run_id,
                execution_generation=execution_generation,  # type: ignore[arg-type]
                lease_token=lease_token,  # type: ignore[arg-type]
                lease_seconds=lease_seconds,
                clear_lease=clear_lease,
                increment_actual_calls=increment_actual_calls,
                **patch,
            )
        return update_analysis_run(run_id, **patch)

    def write_step(*, increment_actual_calls: int = 0, **kwargs: Any) -> dict[str, Any]:
        if cloud_mode:
            return fenced_upsert_analysis_step(
                run_id,
                execution_generation=execution_generation,  # type: ignore[arg-type]
                lease_token=lease_token,  # type: ignore[arg-type]
                lease_seconds=lease_seconds,
                increment_actual_calls=increment_actual_calls,
                **kwargs,
            )
        return upsert_analysis_step(run_id, **kwargs)

    def finish_canceled(*, increment_actual_calls: int = 0) -> dict[str, Any]:
        if cloud_mode:
            try:
                return finish_canceled_analysis_run(
                    run_id,
                    execution_generation=execution_generation,  # type: ignore[arg-type]
                    lease_token=lease_token,  # type: ignore[arg-type]
                    increment_actual_calls=increment_actual_calls,
                )
            finally:
                clear_cancel_flag(run_id, execution_generation)  # type: ignore[arg-type]
        return _finish_canceled(run_id)

    pending_calls = 0
    try:
        run = check_lease()
        if not cloud_mode and run["status"] == "cancel_requested":
            return finish_canceled()

        if cloud_mode:
            settings: dict[str, Any] = {}
            base_url = ""
            api_key = ""
        else:
            settings = load_ai_settings()
            base_url = str(settings.get("baseUrl") or "").strip()
            api_key = str(settings.get("apiKey") or "").strip()
        simple_model = str(run.get("simpleModel") or run.get("model") or "").strip()
        complex_model = str(run.get("complexModel") or run.get("model") or "").strip()
        if not cloud_mode and not (base_url and simple_model and complex_model and api_key):
            return write_run(
                status="interrupted",
                error_code="ai_not_configured",
                error_message="请先在数据管理中配置完整的 AI 接口。",
            )

        if not cloud_mode:
            started_at = run.get("startedAt") or utc_timestamp()
            write_run(
                status="running",
                started_at=started_at,
                error_code="",
                error_message="",
            )
            run = get_analysis_run(run_id)

        plan = build_stage_plan(str(run["mode"]), list(run["analysts"]))
        source_results = collect_analysis_sources(
            ticker=str(run["ticker"]),
            asset_type=str(run["assetType"]),
            effective_date=str(run["effectiveDate"]),
            requested_date=str(run["requestedDate"]),
            analysts=list(run["analysts"]),
        )
        run = check_lease()
        evidence = {
            analyst: real_data
            for analyst, source_result in source_results.items()
            if (real_data := evidence_for_ai(source_result)) is not None
        }
        existing_steps = {step["stepKey"]: step for step in run["steps"]}
        previous_outputs: dict[str, dict[str, Any]] = {
            key: step["output"]
            for key, step in existing_steps.items()
            if step["status"] == "completed" and isinstance(step.get("output"), dict)
        }
        price_structure = _price_structure_summary(evidence)
        has_real_price = _has_real_price(evidence)
        parallel_analysts = any(step.get("inputSummary", {}).get("parallelAnalysts") is True for step in existing_steps.values())

        def prepare(step: dict[str, Any], context: dict[str, Any], data_sources: list, *, parallel: bool = False) -> dict[str, Any]:
            return {
                "step_key": str(step["stepKey"]), "sequence": int(step["sequence"]), "role": str(step["role"]),
                "model": model_for_role(role=str(step["role"]), simple_model=simple_model, complex_model=complex_model),
                "input_summary": {**_input_summary(run, step, context), **({"parallelAnalysts": True} if parallel else {})},
                "data_sources": data_sources, "started_at": utc_timestamp(),
            }

        def analyze(fields, context, runtime=None):
            clock = time.monotonic()
            usage = {"tokens_in": 0, "tokens_out": 0, "calls": 0}
            try:
                output = _call_structured_ai_with_usage(
                    provider=settings.get("provider", "custom"), protocol=settings.get("protocol", "auto"),
                    role=fields["role"], context=context, base_url=base_url, model=fields["model"],
                    api_key=api_key, usage=usage, cloud_runtime=runtime,
                )
            except (OpenAICompatibleRequestError, ValueError, HTTPException) as exc:
                output = None
                error = ("ai_not_configured", str(exc.detail)) if isinstance(exc, HTTPException) else ("external_call_failed", str(exc))
            else:
                error = None
            return output, error, usage, round((time.monotonic() - clock) * 1000)

        def commit_batch(fields_list, results):
            nonlocal pending_calls
            pending_calls = sum(result[2]["calls"] for result in results)
            first_error = None
            for fields, (output, error, usage, duration_ms) in zip(fields_list, results, strict=True):
                if not cloud_mode and check_lease()["status"] == "cancel_requested":
                    raise RunCanceledError(run_id)
                if output is not None:
                    output = _normalize_stage_output(fields["role"], output, has_real_price=has_real_price)
                write_step(
                    **fields, increment_actual_calls=usage["calls"], status="failed" if error else "completed",
                    output=output, error_message=error[1] if error else "", tokens_in=usage["tokens_in"],
                    tokens_out=usage["tokens_out"], completed_at=utc_timestamp(), duration_ms=duration_ms,
                )
                pending_calls -= usage["calls"]
                if output is not None:
                    previous_outputs[fields["step_key"]] = output
                if error and first_error is None:
                    first_error = (fields, error)
                _update_progress(run_id, plan, write_run=write_run)
            if first_error is None:
                return None
            fields, (code, detail) = first_error
            return write_run(clear_lease=True, status="interrupted", current_stage=fields["step_key"],
                             error_code=code, error_message=f"{ROLE_LABELS.get(fields['role'], fields['role'])}调用失败：{detail}")

        def ensure_active():
            current = check_lease()
            if not cloud_mode and current["status"] == "cancel_requested":
                raise RunCanceledError(run_id)

        runnable = []
        downstream = []
        for step in plan:
            key = str(step["stepKey"])
            if not key.startswith("analyst:"):
                downstream.append(step)
                continue
            ensure_active()
            if key in existing_steps and existing_steps[key]["status"] in TERMINAL_STEP_STATUSES:
                continue
            analyst = key.split(":", 1)[1]
            source = source_results.get(analyst) or {"status": "unavailable", "reason": "数据源未返回结果。"}
            data_sources = list(source.get("sources") or [])
            if analyst in evidence:
                runnable.append((step, {"instrument": _instrument_context(run), "publicEvidence": evidence[analyst]}, data_sources))
            else:
                status = str(source.get("status") or "unavailable")
                write_step(step_key=key, sequence=int(step["sequence"]), role=str(step["role"]),
                           status=status if status in {"disabled", "sample", "unavailable"} else "unavailable",
                           output={"availability": status, "reason": source.get("reason") or source.get("error", ""),
                                   "samplePreview": source.get("samplePreview")}, data_sources=data_sources, completed_at=utc_timestamp())
                _update_progress(run_id, plan, write_run=write_run)

        runtime = None
        wave_size = min(3, max(1, len(runnable)))
        if cloud_mode and len(runnable) > 1:
            from app.modules.cloud_byok.runtime import resolve_scenario_runtime
            try:
                runtime = resolve_scenario_runtime("quant_fast")
            except HTTPException as exc:
                return write_run(clear_lease=True, status="interrupted", error_code="ai_not_configured", error_message=str(exc.detail))
            wave_size = max(1, min(wave_size, int(runtime.max_concurrency)))
        for offset in range(0, len(runnable), wave_size):
            ensure_active()
            wave = runnable[offset : offset + wave_size]
            parallel = len(wave) > 1
            parallel_analysts |= parallel
            fields_list = [prepare(*item, parallel=parallel) for item in wave]
            write_run(current_stage="analysts:parallel" if parallel else fields_list[0]["step_key"])
            for fields in fields_list:
                write_step(**fields, status="running")
            if parallel:
                with ThreadPoolExecutor(max_workers=len(wave)) as executor:
                    futures = [executor.submit(copy_context().run, analyze, fields, item[1], runtime)
                               for fields, item in zip(fields_list, wave, strict=True)]
                    results = [future.result() for future in futures]
            else:
                results = [analyze(fields_list[0], wave[0][1], runtime)]
            failed = commit_batch(fields_list, results)
            if failed is not None:
                return failed

        for step in downstream:
            ensure_active()
            key = str(step["stepKey"])
            if key in existing_steps and existing_steps[key]["status"] in TERMINAL_STEP_STATUSES:
                continue
            if not evidence and not any(item.startswith("analyst:") for item in previous_outputs):
                return write_run(clear_lease=True, status="failed", current_stage="data-quality",
                                 error_code="insufficient_data", error_message="所选分析师均未取得真实公开数据，已停止 AI 决策链。")
            context = {"instrument": _instrument_context(run), "publicEvidence": evidence,
                       "completedResearch": {item: previous_outputs[item] for item in sorted(previous_outputs)}}
            role = str(step["role"])
            if price_structure and (role in {"trader", "portfolio_manager"} or role.startswith("risk_")):
                context["priceStructure"] = price_structure
            fields = prepare(step, context, [])
            write_run(current_stage=key)
            write_step(**fields, status="running")
            failed = commit_batch([fields], [analyze(fields, context)])
            if failed is not None:
                return failed

        final = previous_outputs.get("portfolio-manager")
        if not final:
            return write_run(
                clear_lease=True,
                status="interrupted",
                error_code="missing_final_result",
                error_message="最终研究结论未生成。",
            )
        final = _normalize_stage_output("portfolio_manager", final, has_real_price=has_real_price)
        final_result = {
            **final,
            "ticker": run["ticker"],
            "assetType": run["assetType"],
            "effectiveDate": run["effectiveDate"],
            "dataQuality": _data_quality(source_results),
            "riskSnapshot": _risk_snapshot(evidence),
            "provenance": {
                "pipelineVersion": ANALYSIS_PIPELINE_VERSION, "mode": run["mode"], "analysts": list(run["analysts"]),
                "debateRounds": 3 if run["mode"] == "deep" else 1, "simpleModel": simple_model,
                "complexModel": complex_model, "parallelAnalysts": parallel_analysts,
            },
        }
        result = write_run(
            clear_lease=True,
            status="completed",
            current_stage="completed",
            progress=100,
            completed_at=utc_timestamp(),
            final_result=final_result,
            error_code="",
            error_message="",
        )
        export_analysis_run(run_id)
        if cloud_mode:
            clear_cancel_flag(run_id, execution_generation)  # type: ignore[arg-type]
        return result
    except RunCanceledError:
        return finish_canceled(increment_actual_calls=pending_calls)


def model_for_role(*, role: str, simple_model: str, complex_model: str) -> str:
    return complex_model if role in COMPLEX_ROLES else simple_model


def call_structured_ai(
    *, role: str, context: dict[str, Any], base_url: str, model: str, api_key: str,
    provider: str = "custom", protocol: str = "auto",
) -> dict[str, Any]:
    return _call_structured_ai_with_usage(
        role=role,
        context=context,
        base_url=base_url,
        model=model,
        api_key=api_key,
        provider=provider,
        protocol=protocol,
    )


def _call_structured_ai_with_usage(
    *, role: str, context: dict[str, Any], base_url: str, model: str, api_key: str,
    provider: str = "custom", protocol: str = "auto", usage: dict[str, int] | None = None,
    cloud_runtime: Any = None,
) -> dict[str, Any]:
    complete = call_openai_compatible_completion
    if use_cloud_db():
        from app.modules.cloud_byok.runtime import call_scenario_llm, complete_config

        scenario = "quant" if role in COMPLEX_ROLES else "quant_fast"

        def complete(**kwargs):
            if cloud_runtime is not None:
                return complete_config(cloud_runtime, messages=kwargs["messages"], response_format="json",
                                       max_tokens=QUANT_AI_MAX_OUTPUT_TOKENS, timeout=kwargs.get("timeout", 120))
            return call_scenario_llm(
                scenario,
                messages=kwargs["messages"],
                response_format="json",
                max_tokens=QUANT_AI_MAX_OUTPUT_TOKENS,
                timeout=kwargs.get("timeout", 120),
            )

    def invoke_completion(msgs: list[dict[str, Any]]) -> dict[str, Any]:
        result = complete(
            provider=provider,
            protocol=protocol,
            base_url=base_url,
            model=model,
            api_key=api_key,
            messages=msgs,
            timeout=120,
            max_output_tokens=QUANT_AI_MAX_OUTPUT_TOKENS,
        )
        if usage is not None:
            usage["calls"] = usage.get("calls", 0) + 1
            usage["tokens_in"] = usage.get("tokens_in", 0) + int(result.get("tokens_in") or 0)
            usage["tokens_out"] = usage.get("tokens_out", 0) + int(result.get("tokens_out") or 0)
        return result

    messages = _stage_messages(role, context)
    completion = invoke_completion(messages)
    try:
        parsed = parse_structured_response(completion["content"])
        _validate_stage_output(role, parsed)
        return parsed
    except (json.JSONDecodeError, ValueError) as first_error:
        repaired = invoke_completion(
            [
                *messages,
                {"role": "assistant", "content": completion["content"]},
                {
                    "role": "user",
                    "content": (
                        "上一个回答不是有效 JSON 对象。只修复格式并返回 JSON，不要新增证据。"
                    ),
                },
            ]
        )
        try:
            parsed = parse_structured_response(repaired["content"])
            _validate_stage_output(role, parsed)
            return parsed
        except (json.JSONDecodeError, ValueError) as repair_error:
            raise ValueError(f"结构化 JSON 修复失败：{repair_error}") from first_error


def _stage_messages(role: str, context: dict[str, Any]) -> list[dict[str, str]]:
    role_label = ROLE_LABELS.get(role, role)
    schema = _role_schema(role)
    return [
        {
            "role": "system",
            "content": (
                f"你是{role_label}。仅使用提供的公开证据，不得补充任何个人财务或交易信息。"
                "输出必须是一个 JSON 对象，使用中文，事实与推断要分开，信息不足时明确说明。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {"task": _role_task(role), "requiredSchema": schema, **context},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        },
    ]


def _role_task(role: str) -> str:
    if role == "analyst_technical":
        return "结合 metrics、riskMetrics 与 relativeBenchmark 分析趋势、动量、波动、回撤、VaR、相对 SPY 的 Beta 与相关性，注明日期、窗口与样本限制。"
    if role == "analyst_fundamentals":
        return (
            "区分当前估值快照、最新季度报告和预测修订，优先使用 freshnessStatus 为 fresh 的证据；"
            "对 aging 数据明确降权，不得把已排除或过期财务数据当作当前事实。若引用 SEC EDGAR，注明 filedDate 和 form。"
        )
    if role == "analyst_news":
        return (
            "提取最近 7 天的公司事件和风险，按 importanceScore 优先引用直接相关且更新的新闻；"
            "不得把泛市场关联标题与标的直接新闻等权，也不得补充未提供的正文事实。"
        )
    if role.startswith("analyst_"):
        return "提取主要事实、信号、限制和数据质量，形成可供后续辩论引用的研究报告。"
    if role == "bull":
        return "基于已有研究提出多头论据；仅在已有空头论点时回应，否则只做开场陈述，不得虚构对手观点。"
    if role == "bear":
        return "基于已有研究提出空头论据；仅在已有多头论点时回应，否则只做开场陈述，不得虚构对手观点。"
    if role == "research_manager":
        return "不要仅因多空存在分歧就选择持有；若一方证据更扎实，按证据强度选择评级。仅当证据均衡或不足时选择持有，不得强行给出方向。"
    if role == "trader":
        return "给出研究用途的方向、时间周期和推翻条件。只在 priceStructure 有依据时给出报价币种的绝对参考入场及止损价，不得用百分比或区间，否则填 null。"
    if role.startswith("risk_"):
        return "从指定风险偏好复核研究方案，结合可验证的回撤、VaR 与 Beta 提出风险路径和提前预警。"
    return "综合公开证据和风险复核，给出五档研究评级、核心证据、风险、时间周期、推翻条件与数据缺口。证据均衡或不足时不得强行给出方向；没有真实价格依据时，所有参考价填 null。"


def _role_schema(role: str) -> dict[str, str]:
    if role == "portfolio_manager":
        return {
            "rating": "买入|增持|持有|减持|卖出",
            "confidence": "0-100",
            "summary": "string",
            "evidence": "string[]",
            "risks": "string[]",
            "targetPrice": "number|null",
            "entryPrice": "number|null",
            "stopLoss": "number|null",
            "invalidationTriggers": "string[]",
            "missingDataCaveats": "string[]",
            "timeHorizon": "string",
        }
    if role in {"research_manager", "trader"}:
        return {
            "rating": "买入|增持|持有|减持|卖出",
            "summary": "string",
            "evidence": "string[]",
            "risks": "string[]",
            "timeHorizon": "string",
            **({"entryPrice": "number|null", "stopLoss": "number|null", "positionSizing": "string",
                "invalidationConditions": "string[]"} if role == "trader" else {}),
        }
    return {
        "summary": "string",
        "evidence": "string[]",
        "risks": "string[]",
        "dataLimitations": "string[]",
    }


def _normalize_stage_output(role: str, output: dict[str, Any], *, has_real_price: bool) -> dict[str, Any]:
    normalized = dict(output)
    if role in {"research_manager", "trader", "portfolio_manager"}:
        if normalized.get("rating") not in FINAL_RATINGS:
            normalized["rating"] = "持有"
    for key in ("evidence", "risks", "invalidationTriggers", "invalidationConditions", "missingDataCaveats"):
        items = normalized.get(key)
        if key in normalized:
            normalized[key] = [item.strip() for item in items if isinstance(item, str) and item.strip()] if isinstance(items, list) else []
    if role in {"trader", "portfolio_manager"}:
        for key in ("targetPrice", "entryPrice", "stopLoss"):
            normalized[key] = coerce_optional_float(normalized.get(key)) if has_real_price else None
    if role == "portfolio_manager":
        try:
            normalized["confidence"] = max(
                0, min(100, round(float(normalized.get("confidence", 0))))
            )
        except (OverflowError, TypeError, ValueError):
            normalized["confidence"] = 0
        for key in ("evidence", "risks"):
            if not isinstance(normalized.get(key), list):
                normalized[key] = []
        normalized.setdefault("targetPrice", None)
        normalized.setdefault("timeHorizon", "未确定")
        normalized.setdefault("summary", "信息不足，维持中性观察。")
    return normalized


def _validate_stage_output(role: str, output: dict[str, Any]) -> None:
    if not isinstance(output.get("summary"), str) or not output["summary"].strip():
        raise ValueError("结构化结果缺少 summary。")
    if role in {"research_manager", "trader", "portfolio_manager"} and output.get(
        "rating"
    ) not in FINAL_RATINGS:
        raise ValueError("结构化结果缺少有效的五档评级。")


def _instrument_context(run: dict[str, Any]) -> dict[str, Any]:
    return {
        "ticker": run["ticker"],
        "assetType": run["assetType"],
        "effectiveDate": run["effectiveDate"],
        "mode": run["mode"],
    }


def _input_summary(
    run: dict[str, Any], step: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any]:
    public_evidence = context.get("publicEvidence")
    evidence_keys = (
        sorted(public_evidence.keys()) if isinstance(public_evidence, dict) else []
    )
    return {
        "ticker": run["ticker"],
        "effectiveDate": run["effectiveDate"],
        "role": step["role"],
        "round": step.get("round"),
        "evidenceKeys": evidence_keys,
    }


def _data_quality(source_results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    statuses = {
        analyst: str(result.get("status") or "unavailable")
        for analyst, result in source_results.items()
    }
    return {
        "analystStatuses": statuses,
        "availableCount": sum(status == "available" for status in statuses.values()),
        "partial": any(status != "available" for status in statuses.values()),
    }


def _has_real_price(evidence: dict[str, Any]) -> bool:
    technical = evidence.get("technical")
    if not isinstance(technical, dict):
        return False
    recent_bars = technical.get("recentBars")
    if not isinstance(recent_bars, list) or not recent_bars:
        return False
    last = recent_bars[-1]
    return isinstance(last, dict) and coerce_optional_float(last.get("close")) is not None


def _risk_snapshot(evidence: dict[str, Any]) -> dict[str, Any] | None:
    technical = evidence.get("technical")
    if not isinstance(technical, dict) or not isinstance(technical.get("riskMetrics"), dict):
        return None
    risk = technical["riskMetrics"]
    benchmark = technical.get("relativeBenchmark") or {}
    drawdown = risk.get("maxDrawdown") or {}
    return {"asOf": technical.get("asOf"), "from": risk.get("from"), "returns": risk.get("returns"),
            "volatilityPct": risk.get("volatilityPct"), "volatility20dPct": risk.get("volatility20dPct"),
            "maxDrawdownPct": drawdown.get("depthPct"), "maxDrawdownRecovered": drawdown.get("recoveredDate"),
            "var95_1dPct": risk.get("var95_1dPct"), "sharpe": risk.get("sharpe"),
            "beta": benchmark.get("beta"), "correlation": benchmark.get("correlation"),
            "notes": risk.get("notes") or []}


def _price_structure_summary(evidence: dict[str, Any]) -> dict[str, Any]:
    if not _has_real_price(evidence):
        return {}
    technical = evidence["technical"]
    metrics = technical.get("metrics") or {}
    result = {"asOf": technical.get("asOf"), "close": coerce_optional_float(technical["recentBars"][-1]["close"])}
    for key in ("MA20", "MA60", "MA120", "MA200", "ATR14", "BollingerUpper", "BollingerLower",
                "Drawdown20", "Drawdown60", "Drawdown252"):
        value = metrics.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
            result[key] = value
    for key in ("volatilityPct", "var95_1dPct", "beta"):
        value = (_risk_snapshot(evidence) or {}).get(key)
        if value is not None:
            result[key] = value
    return result


def _update_progress(run_id: str, plan: list[dict[str, Any]], *, write_run: Any = None) -> None:
    current = get_analysis_run(run_id)
    completed = sum(
        step["status"] in TERMINAL_STEP_STATUSES for step in current["steps"]
    )
    updater = write_run or update_analysis_run
    updater(
        progress=min(99, round(completed / max(1, len(plan)) * 100)),
    ) if write_run is not None else update_analysis_run(
        run_id,
        progress=min(99, round(completed / max(1, len(plan)) * 100)),
    )


def _finish_canceled(run_id: str) -> dict[str, Any]:
    return update_analysis_run(
        run_id,
        status="canceled",
        current_stage="canceled",
        completed_at=utc_timestamp(),
        error_code="canceled_by_user",
        error_message="任务已按用户请求停止。",
    )
