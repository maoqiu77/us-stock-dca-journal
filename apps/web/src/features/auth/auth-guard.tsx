"use client";

import { CandlestickChartIcon, LoaderCircleIcon } from "lucide-react";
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
  if (loading || !user) {
    return (
      <main className="grid min-h-svh place-items-center bg-background p-6" role="status">
        <div className="flex flex-col items-center gap-3 text-center">
          <div className="flex size-10 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-xs">
            <CandlestickChartIcon className="size-5" aria-hidden />
          </div>
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <LoaderCircleIcon className="size-4 motion-safe:animate-spin" aria-hidden />
            <span>正在验证登录状态…</span>
          </div>
        </div>
      </main>
    );
  }
  return <React.Fragment key={user.uid}>{children}</React.Fragment>;
}
