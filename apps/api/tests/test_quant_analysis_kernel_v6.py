from __future__ import annotations

import json
import unittest
from datetime import date, timedelta
from threading import Barrier
from unittest.mock import patch

from app.modules.quant_analysis import engine, execution, reflection, sources
from app.modules.quant_analysis.risk_metrics import compute_relative_benchmark, compute_risk_metrics
from app.modules.quant_analysis.sec_edgar import SEC_TICKERS_URL, collect_sec_edgar_fundamentals, extract_sec_fundamentals
import test_quant_analysis_execution as execution_fixtures
import test_quant_analysis_reflection as reflection_fixtures


def bars(prices, start=date(2023, 1, 1)):
    return [{"time": (start + timedelta(days=i)).isoformat(), "close": price} for i, price in enumerate(prices)]


def facts(*rows):
    return {"facts": {"us-gaap": {"Revenues": {"units": {"USD": list(rows)}},
                                      "SalesRevenueNet": {"units": {"USD": [dict(rows[0], val=999)]}}}}}


def fact(filed, value):
    return {"start": "2026-04-01", "end": "2026-06-30", "filed": filed, "form": "10-Q", "val": value}


class RiskAndSourcesTest(unittest.TestCase):
    def test_risk_windows_leap_day_and_split_recovery(self):
        data = bars([100, 50, 100], date(2024, 2, 28))
        result = compute_risk_metrics(data)
        self.assertEqual(result["maxDrawdown"], {"depthPct": 50, "peakDate": "2024-02-28", "troughDate": "2024-02-29", "recoveredDate": "2024-03-01"})
        self.assertTrue(any("拆股" in note for note in result["notes"]))
        self.assertIsNone(result["volatilityPct"])
        self.assertIsNone(result["var95_1dPct"])
        self.assertIsNone(result["expectedShortfall95_1dPct"])
        longer = bars(range(100, 100 + 367), date(2023, 2, 28))
        windows = {item["window"]: item for item in compute_risk_metrics(longer)["windows"]}
        self.assertEqual(windows["1y"]["from"], "2023-02-28")
        self.assertEqual(windows["1m"]["from"], "2024-01-29")

    def test_tail_and_benchmark_require_enough_samples(self):
        prices = [100.0]
        reference = [100.0]
        for i in range(260):
            change = -0.05 if i % 5 == 0 else 0.01
            prices.append(prices[-1] * (1 + change))
            reference.append(reference[-1] * (1 + change / 2))
        result = compute_risk_metrics(bars(prices))
        self.assertEqual(result["var95_1dPct"], 5.0)
        self.assertEqual(result["expectedShortfall95_1dPct"], 5.0)
        self.assertGreater(result["volatilityPct"], 0)
        self.assertNotIn("correlation", compute_relative_benchmark(bars(prices[:3]), bars(reference[:3])))
        relative = compute_relative_benchmark(bars(prices), bars(reference))
        self.assertAlmostEqual(relative["beta"], 2)
        self.assertAlmostEqual(relative["correlation"], 1)
        self.assertAlmostEqual(relative["rSquared"], 1)
        json.dumps({"risk": result, "relative": relative}, allow_nan=False)

    def test_sample_benchmark_never_enters_either_relative_metric(self):
        series = bars(range(100, 170))
        with patch.object(sources, "get_chart", side_effect=[{"source": "yahoo", "bars": series}, {"source": "sample", "bars": series}]):
            result = sources.collect_technical("TEST", series[-1]["time"])
        self.assertEqual(result["status"], "available")
        self.assertIsNone(result["data"]["metrics"]["RelativeSPYReturn20"])
        self.assertEqual(result["data"]["relativeBenchmark"]["sharedDates"], 0)
        self.assertEqual([item["name"] for item in result["sources"]], ["yahoo"])

    def test_historical_fred_does_not_fall_back_even_with_key(self):
        with (patch.object(sources, "load_research_settings", return_value={"fredApiKey": "synthetic-test"}),
              patch.object(sources, "_fetch_json", return_value={}),
              patch.object(sources, "_fetch_fred_csv_observation") as csv_fallback):
            result = sources.collect_macro("2026-08-20", include_polymarket=False, historical=True)
        csv_fallback.assert_not_called()
        self.assertEqual(result["status"], "unavailable")

    def test_sec_filing_cutoff_tag_priority_and_age(self):
        data = facts(fact("2026-7-5", 10), fact("2026-07-30", 11), fact("2026-08-29", 12))
        def fetch(url):
            if url == SEC_TICKERS_URL:
                return {"0": {"ticker": "TEST", "cik_str": 123}}
            self.assertTrue(url.endswith("CIK0000000123.json"))
            return data
        result = collect_sec_edgar_fundamentals("test", "2026-08-28", fetcher=fetch)
        self.assertEqual(result["data"]["cik"], "0000000123")
        row, = result["data"]["quarterlyFinancials"]["incomeStatement"]["Revenue"]
        self.assertEqual(row["value"], 11)
        self.assertEqual(row["filedDate"], "2026-07-30")
        first = extract_sec_fundamentals(data, ticker="TEST", cik="123", effective_date="2026-07-06")
        self.assertEqual(first["latestFiledDate"], "2026-07-05")
        self.assertIsNone(extract_sec_fundamentals(data, ticker="TEST", cik="123", effective_date="2026-07-04"))
        self.assertIsNone(extract_sec_fundamentals(data, ticker="TEST", cik="123", effective_date="2026-12-15"))

    def test_sec_fallback_when_nasdaq_has_no_data(self):
        evidence = {"status": "available", "data": {"sourceVendor": "sec-edgar"}, "sources": []}
        with (patch.dict("sys.modules", {"yfinance": None}), patch.object(sources, "_fetch_json", return_value={}),
              patch.object(sources, "collect_sec_edgar_fundamentals", return_value=evidence) as fallback):
            self.assertEqual(sources.collect_fundamentals("TEST", "EQUITY", "2026-08-28"), evidence)
            fallback.assert_called_once_with("TEST", "2026-08-28")

    def test_structured_response_and_price_fail_safely(self):
        self.assertEqual(engine.coerce_optional_float("$1,234.50"), 1234.5)
        for invalid in ("15%", "150-160", "N/A", "1,23", True, float("inf")):
            self.assertIsNone(engine.coerce_optional_float(invalid))
        self.assertEqual(engine.parse_structured_response('Here: {"summary":"brace }", "nested":{}} done'), {"summary": "brace }", "nested": {}})
        self.assertEqual(engine.parse_structured_response('```json\n{"summary":"ok"}'), {"summary": "ok"})
        for invalid in ('[{"x":1}]', '{"nested":{"a":1}', '{"x": 1}{"y": 2}'):
            with self.assertRaises(ValueError):
                engine.parse_structured_response(invalid)


class KernelExecutionTest(unittest.TestCase):
    setUp = execution_fixtures.QuantAnalysisExecutionTest.setUp
    tearDown = execution_fixtures.QuantAnalysisExecutionTest.tearDown
    create_run = execution_fixtures.QuantAnalysisExecutionTest.create_run

    def test_three_analysts_run_together_and_enrich_reports(self):
        selected = ["technical", "news", "macro"]
        source_results = {name: {"status": "available", "data": {"asOf": "2026-08-28"}} for name in selected}
        source_results["technical"]["data"].update(recentBars=[{"close": 110}], riskMetrics={"volatilityPct": 15, "maxDrawdown": {"depthPct": 10}})
        barrier = Barrier(3, timeout=5)
        contexts = []
        def complete(**kw):
            context = json.loads(kw["messages"][-1]["content"])
            contexts.append(context)
            if "completedResearch" not in context:
                barrier.wait()
            return {"content": json.dumps({"rating": "持有", "summary": "公开研究", "targetPrice": "15%", "entryPrice": "$110.50", "stopLoss": "90-95"})}
        with (patch.object(execution, "load_ai_settings", return_value={"baseUrl": "https://example.test", "apiKey": "synthetic-test"}),
              patch.object(execution, "collect_analysis_sources", return_value=source_results),
              patch.object(execution, "call_openai_compatible_completion", side_effect=complete)):
            run = self.create_run(analysts=selected)
            result = execution.execute_analysis_run(run["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(contexts), 11)
        final = result["finalResult"]
        self.assertTrue(final["provenance"]["parallelAnalysts"])
        self.assertEqual(final["riskSnapshot"]["volatilityPct"], 15)
        self.assertEqual(final["entryPrice"], 110.5)
        self.assertIsNone(final["targetPrice"])
        self.assertIsNone(final["stopLoss"])
        self.assertEqual(contexts[-1]["priceStructure"]["close"], 110)
        for term in ("账户", "持仓", "交易流水", "pastLessons"):
            self.assertNotIn(term, json.dumps(contexts, ensure_ascii=False))
        ungrounded = execution._normalize_stage_output("trader", {"entryPrice": 110, "stopLoss": 90}, has_real_price=False)
        self.assertIsNone(ungrounded["entryPrice"])
        self.assertIsNone(ungrounded["stopLoss"])


class ReflectionPromptTest(unittest.TestCase):
    setUp = reflection_fixtures.QuantAnalysisReflectionTest.setUp
    tearDown = reflection_fixtures.QuantAnalysisReflectionTest.tearDown

    def test_short_window_lesson_is_saved_without_reuse(self):
        with (patch.object(reflection, "load_ai_settings", return_value={"baseUrl": "https://example.test", "apiKey": "synthetic-test"}),
              patch.object(reflection, "calculate_five_day_performance", return_value={"tickerReturnPct": 5, "excessReturnPct": 2}),
              patch.object(reflection, "call_openai_compatible_completion", return_value={"content": '{"lesson":"继续观察","verdictCorrect":null}'}) as complete):
            result = reflection.generate_reflection(self.run["id"], today="2026-08-28")
        messages = complete.call_args.kwargs["messages"]
        self.assertIn("短于原结论", messages[0]["content"])
        self.assertIn("SPY", messages[0]["content"])
        self.assertIn("lesson", json.loads(messages[1]["content"])["requiredSchema"])
        self.assertEqual(result["reflection"]["review"]["lesson"], "继续观察")
