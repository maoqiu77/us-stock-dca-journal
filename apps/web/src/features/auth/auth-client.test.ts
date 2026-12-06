import assert from "node:assert/strict";
import test from "node:test";
import { authorizedFetch, registerAuthTokenGetter, registerUnauthorizedHandler, setCloudModeOverrideForTest } from "./auth-client.ts";

test("local requests pass through their original URL and options", async (t) => {
  setCloudModeOverrideForTest(false);
  t.after(() => setCloudModeOverrideForTest(null));
  const options: RequestInit = { signal: new AbortController().signal };
  const mocked = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 204 }));
  await authorizedFetch("http://127.0.0.1:8000/api/me", options);
  assert.deepEqual(mocked.mock.calls[0].arguments, ["http://127.0.0.1:8000/api/me", options]);
});

test("cloud requests refresh a token once and then report unauthorized", async (t) => {
  setCloudModeOverrideForTest(true);
  t.after(() => {
    setCloudModeOverrideForTest(null);
    registerAuthTokenGetter(null);
    registerUnauthorizedHandler(null);
  });
  const refreshes: (boolean | undefined)[] = [];
  const sent: (string | null)[] = [];
  let unauthorized = 0;
  registerAuthTokenGetter(async (force) => {
    refreshes.push(force);
    return force ? "session-refreshed" : "session-initial";
  });
  registerUnauthorizedHandler(() => { unauthorized += 1; });
  t.mock.method(globalThis, "fetch", async (_path: string, init?: RequestInit) => {
    sent.push(new Headers(init?.headers).get("Authorization"));
    assert.equal(init?.redirect, "error");
    assert.equal(init?.cache, "no-store");
    return new Response(null, { status: 401 });
  });
  assert.equal((await authorizedFetch("/api/me")).status, 401);
  assert.deepEqual(refreshes, [undefined, true]);
  assert.deepEqual(sent, ["Bearer session-initial", "Bearer session-refreshed"]);
  assert.equal(unauthorized, 1);
  await assert.rejects(authorizedFetch("https://other.example.invalid/api/me"), /same-origin/);
  assert.equal(sent.length, 2);
});

test("responses from a previous account cannot refresh or enter the current session", async (t) => {
  setCloudModeOverrideForTest(true);
  t.after(() => {
    setCloudModeOverrideForTest(null);
    registerAuthTokenGetter(null);
  });
  registerAuthTokenGetter(async () => "session-old");
  const send = t.mock.method(globalThis, "fetch", async () => {
    registerAuthTokenGetter(async () => "session-new");
    return new Response("old account result");
  });
  const response = await authorizedFetch("/api/me");
  assert.equal(response.status, 401);
  assert.equal(await response.text(), "");
  assert.equal(send.mock.callCount(), 1);
});
