import { IS_CLOUD_MODE } from "../../lib/app-mode.ts";

type TokenGetter = (forceRefresh?: boolean) => Promise<string | null>;
let tokenGetter: TokenGetter | null = null;
let unauthorizedHandler: (() => void) | null = null;
let cloudModeOverride: boolean | null = null;

export function registerAuthTokenGetter(getter: TokenGetter | null) {
  tokenGetter = getter;
}

export function registerUnauthorizedHandler(handler: (() => void) | null) {
  unauthorizedHandler = handler;
}

export function setCloudModeOverrideForTest(enabled: boolean | null) {
  cloudModeOverride = enabled;
}

export function captureAuthSession() {
  const current = tokenGetter;
  return () => current !== null && current === tokenGetter;
}

export async function authorizedFetch(path: string, init?: RequestInit): Promise<Response> {
  if (!(cloudModeOverride ?? IS_CLOUD_MODE)) return fetch(path, init);
  if (!path.startsWith("/api/") || path.includes("\\")) {
    throw new Error("Cloud API requests must use same-origin /api/ paths");
  }
  const getToken = tokenGetter;
  const onUnauthorized = unauthorizedHandler;
  const unauthorized = () => new Response(null, { status: 401 });
  if (!getToken) return unauthorized();

  const send = (token: string) => {
    const headers = new Headers(init?.headers);
    headers.set("Authorization", `Bearer ${token}`);
    return fetch(path, { ...init, headers, redirect: "error", cache: "no-store" });
  };
  const token = await getToken().catch(() => null);
  if (tokenGetter !== getToken) return unauthorized();
  if (!token) {
    onUnauthorized?.();
    return unauthorized();
  }
  const response = await send(token);
  if (tokenGetter !== getToken) return unauthorized();
  if (response.status !== 401) return response;
  const fresh = await getToken(true).catch(() => null);
  if (tokenGetter !== getToken) return unauthorized();
  if (!fresh) {
    onUnauthorized?.();
    return response;
  }
  const retried = await send(fresh);
  if (tokenGetter !== getToken) return unauthorized();
  if (retried.status === 401) onUnauthorized?.();
  return retried;
}
