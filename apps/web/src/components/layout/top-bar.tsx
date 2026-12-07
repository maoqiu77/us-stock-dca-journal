"use client";

import { MoonIcon, NotebookPenIcon, RefreshCwIcon, SunIcon, UserRoundIcon } from "lucide-react";
import { useTheme } from "next-themes";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Separator } from "@/components/ui/separator";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useUserRecords } from "@/features/ai-journal/user-records-panel";
import { useAuth } from "@/features/auth/auth-context";
import { useTradingData } from "@/features/platform/trading-data-context";
import { getPlatformViewMeta, type PlatformView } from "@/features/platform/types";
import { IS_CLOUD_MODE } from "@/lib/app-mode";

export function TopBar({ activeView, onViewChange, onMarketRefresh }: {
  activeView: PlatformView;
  onViewChange: (view: PlatformView) => void;
  onMarketRefresh: () => void;
}) {
  const { user, signOut } = useAuth();
  const { resolvedTheme, setTheme } = useTheme();
  const { storageStatus } = useTradingData();
  const { openDialog, dueCount } = useUserRecords();
  const viewMeta = getPlatformViewMeta(activeView);
  const accountName = user?.displayName || user?.email;
  const showMarketRefresh = activeView === "overview" || activeView === "market-board" || activeView === "quant";

  return (
    <header className="sticky top-0 z-30 shrink-0 border-b border-border/80 bg-background/90 pt-[env(safe-area-inset-top)] backdrop-blur-md">
      <div className="flex h-14 items-center gap-2.5 px-3.5 md:gap-3 md:px-5">
        <SidebarTrigger className="hidden md:inline-flex" />
        <Separator orientation="vertical" className="hidden h-4 md:block" />
        <div className="min-w-0 flex-1">
          <div className="truncate text-base font-semibold tracking-tight md:text-sm md:font-medium">{viewMeta.title}</div>
          <div className="hidden truncate text-xs text-muted-foreground sm:block">{viewMeta.description}</div>
        </div>
        {storageStatus === "saving" && <Badge variant="secondary" role="status">保存中…</Badge>}
        <Button variant="ghost" size="sm" onClick={openDialog} className="hidden gap-1.5 text-muted-foreground hover:text-foreground md:inline-flex">
          <NotebookPenIcon aria-hidden />判断与政策
          {dueCount > 0 && <Badge className="h-4.5 min-w-4.5 px-1 text-[10px] tabular-nums">{dueCount}</Badge>}
        </Button>
        {showMarketRefresh && <Tooltip>
          <TooltipTrigger render={<Button variant="ghost" size="icon-sm" className="max-md:size-11" onClick={onMarketRefresh} aria-label="刷新行情" />}>
            <RefreshCwIcon aria-hidden />
          </TooltipTrigger>
          <TooltipContent>刷新行情</TooltipContent>
        </Tooltip>}
        <Tooltip>
          <TooltipTrigger render={<Button variant="ghost" size="icon-sm" className="hidden md:inline-flex" onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")} aria-label="切换主题" />}>
            {resolvedTheme === "dark" ? <SunIcon aria-hidden /> : <MoonIcon aria-hidden />}
          </TooltipTrigger>
          <TooltipContent>切换主题</TooltipContent>
        </Tooltip>
        {IS_CLOUD_MODE && <DropdownMenu>
          <DropdownMenuTrigger render={<Button variant="ghost" className="hidden gap-2 md:inline-flex" aria-label="账号菜单" />}>
            <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary" aria-hidden>{accountName ? Array.from(accountName)[0].toUpperCase() : <UserRoundIcon />}</span>
            <span className="max-w-28 truncate">{accountName || "账号"}</span>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-56">
            <DropdownMenuGroup><DropdownMenuLabel className="grid gap-1">
              <span className="truncate text-foreground">{user?.email || accountName || "当前账号"}</span><span>云端账号隔离</span>
            </DropdownMenuLabel></DropdownMenuGroup>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={openDialog}>判断与投资政策</DropdownMenuItem>
            <DropdownMenuItem onClick={() => onViewChange("data")}>交易记录</DropdownMenuItem>
            <DropdownMenuItem onClick={() => onViewChange("ai-settings")}>AI 模型配置</DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onClick={() => void signOut().catch(() => toast.error("退出失败，请重试。"))}>退出登录</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>}
      </div>
    </header>
  );
}
