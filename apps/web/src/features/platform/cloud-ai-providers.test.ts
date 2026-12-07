import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const api = readFileSync(new URL("./api.ts", import.meta.url), "utf8");
const view = readFileSync(new URL("./views/cloud-ai-providers-view.tsx", import.meta.url), "utf8");

test("cloud configuration uses authorized requests and displays only masked stored credentials", () => {
  assert.match(api, /CLOUD_PROVIDERS_PATH = "\/api\/ai-providers"/);
  assert.match(api, /fetchCloudAiProviders = \(\) => requestJson/);
  assert.match(view, /type="password"/);
  assert.match(view, /channel\?\.api_key_mask/);
  assert.doesNotMatch(view, /channel\??\.api_key\b|localStorage|sessionStorage/);
  assert.match(view, /api_key: credential\.trim\(\) \|\| undefined/);
});

test("cloud BYOK view renders localized select labels, empty-state onboarding and iOS-safe inputs", () => {
  assert.doesNotMatch(view, /<SelectValue\s*\/>/);
  assert.match(view, /<SelectValue>\{selectedLabel\}<\/SelectValue>/);
  assert.match(view, /<SelectValue>\{presetLabel\}<\/SelectValue>/);
  assert.match(view, /<SelectValue>\{formatLabel\}<\/SelectValue>/);
  assert.match(view, /3 步完成自带模型（BYOK）配置/);
  assert.match(view, /items\.length > 0 && selectedRouting && slots\.map/);
  assert.ok((view.match(/text-base md:h-9 md:text-sm/g) ?? []).length >= 7);
  assert.ok((view.match(/data-\[size=default\]:h-11/g) ?? []).length >= 3);
});
