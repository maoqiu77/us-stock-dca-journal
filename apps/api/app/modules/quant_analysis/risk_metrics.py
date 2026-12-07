"""Deterministic research statistics over dated daily closes, not forecasts."""
from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from math import isfinite, sqrt
from typing import Any

import numpy as np

MIN_VOLATILITY_RETURNS = 20
MIN_BETA_RETURNS = 60
MIN_VAR_RETURNS = 100
MIN_SHORTFALL_RETURNS = 250
MIN_CORRELATION_DATES = 4
MIN_ANNUALIZED_CALENDAR_DAYS = 90
SPLIT_LIKE_DROP = -0.45


def _closes(bars: list[dict[str, Any]]) -> dict[date, float]:
    closes: dict[date, float] = {}
    for bar in bars:
        if not isinstance(bar, dict) or isinstance(bar.get("close"), bool):
            continue
        try:
            day = date.fromisoformat(str(bar.get("time", ""))[:10])
            close = float(bar.get("close"))
        except (TypeError, ValueError, OverflowError):
            continue
        if isfinite(close) and close > 0:
            closes[day] = close
    return dict(sorted(closes.items()))


def _number(value: float) -> float | None:
    return round(float(value), 6) if isfinite(value) else None


def _months_before(day: date, months: int) -> date:
    year, month_index = divmod(day.year * 12 + day.month - 1 - months, 12)
    month = month_index + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def _max_drawdown(days: list[date], series: np.ndarray) -> dict[str, Any]:
    peak = peak_index = trough_index = 0
    depth = 0.0
    for idx in range(1, len(days)):
        if series[idx] >= series[peak]:
            peak = idx
        drop = 1 - series[idx] / series[peak]
        if drop > depth:
            depth, peak_index, trough_index = drop, peak, idx
    recovery = next((days[idx].isoformat() for idx in range(trough_index + 1, len(days))
                     if depth and series[idx] >= series[peak_index]), None)
    return {"depthPct": _number(depth * 100), "peakDate": days[peak_index].isoformat(),
            "troughDate": days[trough_index].isoformat(), "recoveredDate": recovery}


def compute_risk_metrics(bars: list[dict[str, Any]], *, per_year: int = 252) -> dict[str, Any]:
    closes = _closes(bars)
    days = list(closes)
    if len(days) < 2:
        return {"returns": 0, "windows": [], "volatilityPct": None, "volatility20dPct": None,
                "var95_1dPct": None, "expectedShortfall95_1dPct": None, "notes": ["有效收盘价不足。"]}
    prices = np.array(list(closes.values()))
    with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
        returns = prices[1:] / prices[:-1] - 1
        if not np.isfinite(returns).all():
            return {"returns": 0, "windows": [], "volatilityPct": None, "volatility20dPct": None,
                    "var95_1dPct": None, "expectedShortfall95_1dPct": None, "notes": ["收盘价比例不可计算。"]}
        end = days[-1]
        notes = ["风险比率按无风险利率为 0 计算。"]
        windows = []
        for label, start in (("1w", end - timedelta(days=7)), ("1m", _months_before(end, 1)),
                             ("3m", _months_before(end, 3)), ("6m", _months_before(end, 6)),
                             ("ytd", date(end.year - 1, 12, 31)), ("1y", _months_before(end, 12))):
            if days[0] <= start:
                idx = next(i for i in range(len(days) - 1, -1, -1) if days[i] <= start)
                windows.append({"window": label, "from": days[idx].isoformat(),
                                "returnPct": _number((prices[-1] / prices[idx] - 1) * 100)})
        span = (end - days[0]).days
        ratio = prices[-1] / prices[0]
        annual = _number((np.power(ratio, 365.25 / span) - 1) * 100) if span >= MIN_ANNUALIZED_CALENDAR_DAYS else None
        count = len(returns)
        volatility = volatility20 = sharpe = sortino = var = shortfall = None
        scale = sqrt(per_year)
        if count >= MIN_VOLATILITY_RETURNS:
            volatility = float(np.std(returns, ddof=1)) * scale
            volatility20 = float(np.std(returns[-20:], ddof=1)) * scale
            downside = float(np.sqrt(np.mean(np.minimum(returns, 0) ** 2))) * scale
            annual_mean = float(np.mean(returns)) * per_year
            sharpe = _number(annual_mean / volatility) if volatility else None
            sortino = _number(annual_mean / downside) if downside else None
        else:
            notes.append("不足 20 个收益样本，未计算波动率与风险比率。")
        if count >= MIN_VAR_RETURNS:
            cutoff = np.quantile(returns, 0.05)
            var = _number(max(0.0, -cutoff) * 100)
            if count >= MIN_SHORTFALL_RETURNS:
                shortfall = _number(max(0.0, -np.mean(returns[returns <= cutoff])) * 100)
        else:
            notes.append("不足 100 个收益样本，未计算历史 VaR。")
        if count < MIN_SHORTFALL_RETURNS:
            notes.append("不足 250 个收益样本，未计算历史预期损失。")
        if np.any(returns <= SPLIT_LIKE_DROP):
            notes.append("存在单日下跌至少 45% 的记录，可能包含未复权拆股等公司行动。")
        drawdown = _max_drawdown(days, prices)
        depth = drawdown["depthPct"]
        best, worst = int(np.argmax(returns)), int(np.argmin(returns))
        return {
            "from": days[0].isoformat(), "to": end.isoformat(), "returns": count, "windows": windows,
            "totalReturnPct": _number((ratio - 1) * 100), "annualizedReturnPct": annual,
            "volatilityPct": _number(volatility * 100) if volatility is not None else None,
            "volatility20dPct": _number(volatility20 * 100) if volatility20 is not None else None,
            "maxDrawdown": drawdown, "var95_1dPct": var, "expectedShortfall95_1dPct": shortfall,
            "bestDay": {"date": days[best + 1].isoformat(), "returnPct": _number(returns[best] * 100)},
            "worstDay": {"date": days[worst + 1].isoformat(), "returnPct": _number(returns[worst] * 100)},
            "sharpe": sharpe, "sortino": sortino, "calmar": _number(annual / depth) if annual is not None and depth else None,
            "notes": notes,
        }


def compute_relative_benchmark(
    ticker_bars: list[dict[str, Any]], benchmark_bars: list[dict[str, Any]],
    *, benchmark: str = "SPY", per_year: int = 252,
) -> dict[str, Any]:
    asset, reference = _closes(ticker_bars), _closes(benchmark_bars)
    days = sorted(asset.keys() & reference.keys())
    result: dict[str, Any] = {"benchmark": benchmark, "sharedDates": len(days), "notes": []}
    if len(days) < MIN_CORRELATION_DATES:
        result["notes"].append("共同交易日不足 4 天，无法计算相关性与 Beta。")
        return result
    a, b = (np.array([series[day] for day in days]) for series in (asset, reference))
    with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
        ra, rb = a[1:] / a[:-1] - 1, b[1:] / b[:-1] - 1
        if not (np.isfinite(ra).all() and np.isfinite(rb).all()):
            result["notes"].append("共同交易日的收益比例不可计算。")
            return result
        covariance = np.cov(ra, rb)
        va, vb, cov = covariance[0, 0], covariance[1, 1], covariance[0, 1]
        correlation = cov / sqrt(va) / sqrt(vb) if va > 0 and vb > 0 else None
        if correlation is not None and isfinite(correlation):
            correlation = max(-1.0, min(1.0, correlation))
        result.update(fromDate=days[0].isoformat(), toDate=days[-1].isoformat(), returns=len(ra),
                      correlation=_number(correlation) if correlation is not None else None,
                      rSquared=_number(correlation ** 2) if correlation is not None else None,
                      beta=None, annualizedAlphaPct=None, trackingErrorPct=None, informationRatio=None)
        if len(ra) >= MIN_BETA_RETURNS:
            differences = ra - rb
            tracking = float(np.std(differences, ddof=1)) * sqrt(per_year)
            result["trackingErrorPct"] = _number(tracking * 100)
            if tracking > 0:
                result["informationRatio"] = _number(np.mean(differences) * per_year / tracking)
            if vb > 0:
                beta = cov / vb
                result["beta"] = _number(beta)
                result["annualizedAlphaPct"] = _number((np.mean(ra) - beta * np.mean(rb)) * per_year * 100)
                result["notes"].append("Alpha 按无风险利率为 0 计算。")
            else:
                result["notes"].append("基准收益无波动，未计算 Beta。")
        else:
            result["notes"].append("不足 60 个共同收益样本，未计算 Beta。")
        result["excessReturns"] = []
        for window in (20, 60, 252):
            if len(days) <= window:
                continue
            idx = -window - 1
            ar, br = (a[-1] / a[idx] - 1) * 100, (b[-1] / b[idx] - 1) * 100
            result["excessReturns"].append({"window": f"{window}d", "from": days[idx].isoformat(),
                                            "assetPct": _number(ar), "benchmarkPct": _number(br), "excessPct": _number(ar - br)})
        return result
