"use client";

import { MoonIcon, RefreshCwIcon, ShieldCheckIcon, SunIcon } from "lucide-react";
import { useTheme } from "next-themes";

import { useAuth } from "@/features/auth/auth-context";
import { IS_CLOUD_MODE } from "@/lib/app-mode";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { SidebarTrigger } from "@/components/ui/sidebar";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  getPlatformViewMeta,
  type PlatformView,
} from "@/features/platform/types";

export function TopBar({
  activeView,
  onMarketRefresh,
}: {
  activeView: PlatformView;
  onMarketRefresh: () => void;
}) {
  const { user, signOut } = useAuth();
  const { resolvedTheme, setTheme } = useTheme();
  const nextTheme = resolvedTheme === "dark" ? "light" : "dark";
  const viewMeta = getPlatformViewMeta(activeView);

  return (
    <header className="flex min-h-14 shrink-0 items-center gap-3 border-b bg-background px-3 pt-[env(safe-area-inset-top)] md:px-4">
      <SidebarTrigger className="hidden md:inline-flex" />
      <Separator orientation="vertical" className="hidden h-5 md:block" />
      <div className="flex min-w-0 flex-1 items-center gap-3">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium">{viewMeta.title}</div>
          <div className="hidden truncate text-xs text-muted-foreground sm:block">
            {viewMeta.description}
          </div>
        </div>
      </div>
      {IS_CLOUD_MODE ? (
        <div className="hidden min-w-0 items-center gap-2 sm:flex">
          <span className="hidden max-w-40 truncate text-xs text-muted-foreground md:inline">{user?.email ?? user?.displayName}</span>
          <Button size="sm" variant="outline" onClick={() => void signOut().catch(() => toast.error("退出失败，请重试。"))}>退出登录</Button>
        </div>
      ) : (
        <div className="hidden items-center gap-2 text-xs text-muted-foreground md:flex">
          <ShieldCheckIcon />
          <span>storage/local 已隔离</span>
        </div>
      )}
      <Tooltip>
        <TooltipTrigger
          render={
            <Button
              variant="outline"
              size="icon-sm"
              onClick={onMarketRefresh}
            />
          }
        >
          <RefreshCwIcon />
          <span className="sr-only">刷新</span>
        </TooltipTrigger>
        <TooltipContent>刷新行情</TooltipContent>
      </Tooltip>
      <Tooltip>
        <TooltipTrigger
          render={
            <Button
              variant="outline"
              size="icon-sm"
              onClick={() => setTheme(nextTheme)}
            />
          }
        >
          {resolvedTheme === "dark" ? <SunIcon /> : <MoonIcon />}
          <span className="sr-only">切换主题</span>
        </TooltipTrigger>
        <TooltipContent>切换主题</TooltipContent>
      </Tooltip>
    </header>
  );
}
