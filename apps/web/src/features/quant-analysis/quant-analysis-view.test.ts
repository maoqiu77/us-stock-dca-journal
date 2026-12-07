import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

function readSource(path: string) {
  return readFileSync(new URL(path, import.meta.url), "utf-8");
}

test("quant analysis remains lazy loaded in the simplified navigation", () => {
  const workspace = readSource("../platform/platform-workspace.tsx");
  const navigation = readSource("../platform/types.ts");

  assert.match(workspace, /features\/quant-analysis\/quant-analysis-view/);
  assert.match(workspace, /activeView === "quant"/);
  assert.ok(navigation.indexOf('id: "overview"') < navigation.indexOf('id: "ai"'));
  assert.ok(navigation.indexOf('id: "ai"') < navigation.indexOf('id: "quant"'));
  assert.match(navigation, /title: "交易记录"/);
  assert.match(navigation, /title: "AI 模型配置"/);
});

test("quant view exposes full run lifecycle and historical safeguards", () => {
  const source = readSource("./quant-analysis-view.tsx");

  assert.match(source, /useState<QuantAnalyst\[\]>\(\["technical"\]\)/);
  assert.match(source, /2_000/);
  assert.match(source, /forceRegenerate: true/);
  assert.match(source, /cancelQuantAnalysisRun/);
  assert.match(source, /resumeQuantAnalysisRun/);
  assert.match(source, /createQuantAnalysisReflection/);
  assert.match(source, /deleteQuantAnalysisRun/);
  assert.match(source, /删除历史记录/);
  assert.match(source, /历史日期不使用当前基本面快照和社交情绪/);
  assert.match(source, /宏观数据固定历史 vintage/);
  assert.match(source, /当前 Polymarket 已排除/);
  assert.match(source, /最新季报 45 天内优先/);
  assert.match(source, /最近 7 天 · 越新权重越高/);
  assert.match(source, /Yahoo News \/ Nasdaq/);
  assert.match(source, /最近 14 天/);
  assert.match(source, /预计 AI 调用/);
  assert.match(source, /nativeButton=\{false\}/);
});

test("research settings card never asks the API to return a plaintext key", () => {
  const source = readSource("./research-settings-card.tsx");

  assert.match(source, /hasFredApiKey/);
  assert.match(source, /fredApiKeyMasked/);
  assert.match(source, /clearFredApiKey/);
  assert.doesNotMatch(source, /settings\.fredApiKey[^M]/);
});

test("quant report distinguishes computed risks, caveats and upstream sources", () => {
  const source = readSource("./quant-analysis-view.tsx");
  for (const label of ["量化风险画像", "推翻条件与提前预警", "analysts:parallel", "SEC EDGAR", "计算口径与限制"]) {
    assert.ok(source.includes(label), label);
  }
});

test("quant controls provide mobile-friendly card toggles and 44px touch targets", () => {
  const source = readSource("./quant-analysis-view.tsx");
  const topBar = readSource("../../components/layout/top-bar.tsx");
  assert.match(source, /toggleAnalyst\(analyst\.id, !checked\)/);
  assert.match(source, /id="quant-ticker"[\s\S]*?h-11 text-base uppercase md:h-10 md:text-sm/);
  assert.match(source, /value="quick" className="min-h-11/);
  assert.match(source, /className="min-h-11 md:min-h-10"/);
  assert.match(topBar, /max-md:size-11[^>]*aria-label="刷新行情"/);
});
