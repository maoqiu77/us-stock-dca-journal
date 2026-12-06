import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

test("standalone manifest and iOS metadata point to correctly sized icons", () => {
  const manifest = JSON.parse(read("../../../public/manifest.json"));
  assert.equal(manifest.display, "standalone");
  assert.deepEqual(manifest.icons.map(({ sizes, purpose }: { sizes: string; purpose: string }) => [sizes, purpose]), [
    ["192x192", "any"], ["512x512", "any"], ["512x512", "maskable"],
  ]);
  for (const [path, size] of [...manifest.icons.map(({ src, sizes }: { src: string; sizes: string }) => [src, parseInt(sizes, 10)]), ["/icons/apple-touch-icon.png", 180]]) {
    const png = readFileSync(new URL(`../../../public${path}`, import.meta.url));
    assert.equal(png.subarray(0, 8).toString("hex"), "89504e470d0a1a0a");
    assert.equal(png.readUInt32BE(16), size);
    assert.equal(png.readUInt32BE(20), size);
  }
  assert.match(read("../../app/layout.tsx"), /viewportFit: "cover"/);
  assert.match(read("../../app/layout.tsx"), /manifest: "\/manifest.json"/);
  assert.match(read("../../app/layout.tsx"), /appleWebApp/);
});

test("service worker explicitly excludes authenticated and dynamic resources", () => {
  const source = read("../../../public/sw.js");
  for (const boundary of ['startsWith("/api/")', 'startsWith("/login/")', 'has("authorization")', '=== "navigate"', "no-store|private", 'credentials: "omit"']) {
    assert.ok(source.includes(boundary), boundary);
  }
});

test("touch chart and screenshot flow preserve scrolling and require confirmation", () => {
  assert.match(read("../charts/market-chart.tsx"), /vertTouchDrag: false/);
  const source = read("./views/position-screenshot-import.tsx");
  assert.match(source, /accept="image\/\*"/);
  assert.doesNotMatch(source.slice(source.indexOf("function handleFiles"), source.indexOf("function updateRow")), /recognition\.mutate/);
  assert.match(source, /recognition\.mutate\(pendingFiles\)/);
  assert.match(source, /确认发送给 AI 识别/);
});

test("cloud login and settings share disclosures and omit local updater", () => {
  assert.match(read("../../app/login/page.tsx"), /<ComplianceNotice compact/);
  const settings = read("./views/ai-model-settings-view.tsx");
  const cloud = settings.slice(settings.indexOf("if (IS_CLOUD_MODE)"), settings.indexOf("<AiConnectionCard"));
  assert.match(cloud, /<ComplianceNotice/);
  assert.match(cloud, /<CloudAccountDataCard/);
  assert.doesNotMatch(cloud, /<SoftwareUpdateCard/);
});
