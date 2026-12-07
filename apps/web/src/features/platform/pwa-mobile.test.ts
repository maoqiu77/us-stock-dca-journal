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

test("healthy workspaces keep recovery controls and empty review notices out of the shell", () => {
  const ledger = read("./trading-data-context.tsx");
  assert.match(ledger, /const saveStatusPanel = hasSaveIssue \? \([\s\S]*?\) : null/);
  assert.match(ledger, /exportBrowserDrafts: \(\) => void/);
  assert.match(ledger, /downloadFullLocalBackup: \(\) => Promise<void>/);
  const records = read("../ai-journal/user-records-panel.tsx");
  assert.match(records, /export function UserRecordsProvider/);
  assert.match(records, /export function useUserRecords/);
  assert.match(records, /due\.length > 0 && \(!activeView \|\| activeView === "overview" \|\| activeView === "ai"\)/);
  const topBar = read("../../components/layout/top-bar.tsx");
  assert.match(topBar, /const showMarketRefresh = activeView === "overview" \|\| activeView === "market-board" \|\| activeView === "quant"/);
  assert.match(topBar, /\{showMarketRefresh && <Tooltip>/);
  assert.match(topBar, /<header[^>]*env\(safe-area-inset-top\)[^>]*>\s*<div className="flex h-14/);
});

test("login redesign preserves both app modes, auth entry points and mobile controls", () => {
  const login = read("../../app/login/page.tsx");
  assert.match(login, /if \(!IS_CLOUD_MODE \|\| auth\.user\) router\.replace\("\/"\)/);
  assert.match(login, /if \(!IS_CLOUD_MODE \|\| auth\.user\) return null/);
  for (const action of ["signInWithGoogle", "signInWithEmail", "signUpWithEmail", "resetPassword"]) assert.ok(login.includes(`auth.${action}`), action);
  assert.match(login, /type=\{showPassword \? "text" : "password"\}/);
  assert.match(login, /"隐藏密码" : "显示密码"/);
  assert.match(login, /setShowPassword\(false\)/);
  assert.match(login, /env\(safe-area-inset-top\)/);
  assert.match(login, /env\(safe-area-inset-bottom\)/);
  assert.equal((login.match(/text-base md:text-sm/g) ?? []).length, 2);
  assert.match(login, /<ComplianceNotice compact/);
});

test("AI calendar and trade ledger preserve Phase 3B mobile safeguards", () => {
  const aiView = read("./views/ai-advice-view.tsx");
  assert.match(aiView, /前往 AI 模型配置/);
  assert.match(aiView, /onNavigate\("ai-settings"\)/);
  assert.match(aiView, /xl:max-h-\[60vh\]/);
  assert.doesNotMatch(aiView, /className="[^"]*flex max-h-\[60vh\]/);

  const ledgerView = read("./views/data-management-view.tsx");
  assert.doesNotMatch(ledgerView, /<SelectValue\s*\/>/);
  assert.ok((ledgerView.match(/h-11 text-base/g) ?? []).length >= 6);
});

test("GCS backup script and deploy guide preserve GCE permission and upload safeguards", () => {
  const backupScript = read("../../../../../deploy/backup_db.sh");
  const deployReadme = read("../../../../../deploy/README.md");
  assert.match(backupScript, /CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=false/);
  assert.match(deployReadme, /roles\/storage\.objectViewer/);
  assert.match(deployReadme, /\/snap\/bin/);
});
