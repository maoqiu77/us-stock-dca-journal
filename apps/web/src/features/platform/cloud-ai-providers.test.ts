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
