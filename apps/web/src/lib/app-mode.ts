export const APP_MODE = process.env.NEXT_PUBLIC_APP_MODE === "cloud" ? "cloud" : "local";
export const IS_CLOUD_MODE = APP_MODE === "cloud";

export function getFirebasePublicConfig() {
  const config = {
    apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY,
    authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN,
    projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID,
    appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID,
  };
  return { config, configured: Boolean(config.apiKey && config.authDomain && config.projectId) };
}

export function cloudDraftPrefix(uid: string) {
  return `stock-platform-cloud:${encodeURIComponent(uid)}:ledger`;
}
