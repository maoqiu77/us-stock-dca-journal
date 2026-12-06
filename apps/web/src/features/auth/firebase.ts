"use client";

import { getApps, initializeApp } from "firebase/app";
import { getAuth } from "firebase/auth";
import { getFirebasePublicConfig, IS_CLOUD_MODE } from "@/lib/app-mode";

export function getCloudAuth() {
  const { config, configured } = getFirebasePublicConfig();
  if (!IS_CLOUD_MODE || !configured) return null;
  const name = "stocklab-cloud";
  const app = getApps().find((item) => item.name === name) ?? initializeApp(config, name);
  return getAuth(app);
}
