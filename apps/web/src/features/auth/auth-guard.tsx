"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { IS_CLOUD_MODE } from "@/lib/app-mode";
import { useAuth } from "./auth-context";

export function AuthGuard({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const { user, loading } = useAuth();
  React.useEffect(() => {
    if (IS_CLOUD_MODE && !loading && !user) router.replace("/login");
  }, [loading, router, user]);
  if (!IS_CLOUD_MODE) return <>{children}</>;
  if (loading || !user) return <main className="p-6 text-sm text-muted-foreground" role="status">正在读取登录状态…</main>;
  return <React.Fragment key={user.uid}>{children}</React.Fragment>;
}
