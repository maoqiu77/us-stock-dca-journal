"use client";

import { useState, type ReactNode } from "react";
import { ChevronRightIcon, DatabaseIcon, LogOutIcon, MoonIcon, NotebookPenIcon, RefreshCwIcon, SlidersHorizontalIcon, SunIcon, UserRoundIcon, type LucideIcon } from "lucide-react";
import { useTheme } from "next-themes";
import { toast } from "sonner";
import { ComplianceNotice } from "@/components/compliance-notice";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { useUserRecords } from "@/features/ai-journal/user-records-panel";
import { useAuth } from "@/features/auth/auth-context";
import { getPlatformViewMeta, type PlatformView } from "@/features/platform/types";
import { IS_CLOUD_MODE } from "@/lib/app-mode";
import { cn } from "@/lib/utils";

const primaryViews = ["overview", "market-board", "ai", "quant"] as const;
const navButton = "flex min-h-12 min-w-0 flex-col items-center justify-center gap-0.5 rounded-lg focus-visible:outline-2 focus-visible:outline-ring";

export function MobileBottomNav({ activeView, onViewChange, onMarketRefresh }: {
  activeView: PlatformView;
  onViewChange: (view: PlatformView) => void;
  onMarketRefresh: () => void;
}) {
  const [open, setOpen] = useState(false);
  const { user, signOut } = useAuth();
  const { resolvedTheme, setTheme } = useTheme();
  const { dueCount, openDialog } = useUserRecords();
  const inSettings = activeView === "data" || activeView === "ai-settings";
  const accountName = user?.displayName || user?.email;
  const isDark = resolvedTheme === "dark";
  function selectView(view: PlatformView) {
    onViewChange(view);
    setOpen(false);
  }
  return (
    <nav aria-label="移动导航" className="fixed inset-x-0 bottom-0 z-40 border-t border-border/80 bg-background/95 pr-[env(safe-area-inset-right)] pb-[env(safe-area-inset-bottom)] pl-[env(safe-area-inset-left)] backdrop-blur-md md:hidden">
      <div className="grid h-[3.75rem] grid-cols-5 items-center px-1">
        {primaryViews.map((view) => {
          const { title, icon } = getPlatformViewMeta(view);
          return <button key={view} type="button" className={navButton} aria-current={activeView === view ? "page" : undefined} onClick={() => onViewChange(view)}>
            <NavLabel icon={icon} label={view === "quant" ? "量化" : title} active={activeView === view} />
          </button>;
        })}
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetTrigger render={<button type="button" className={navButton} aria-label={dueCount > 0 ? `我的，${dueCount} 条到期复盘` : undefined} />}>
            <NavLabel icon={UserRoundIcon} label="我的" active={inSettings || open} notify={dueCount > 0} />
          </SheetTrigger>
          <SheetContent side="bottom" className="max-h-[88dvh] gap-0 overflow-y-auto rounded-t-2xl pb-[calc(1rem+env(safe-area-inset-bottom))] md:hidden">
            <div aria-hidden className="mx-auto mt-2.5 h-1 w-10 shrink-0 rounded-full bg-muted-foreground/25" />
            <SheetHeader className="pr-12">
              <SheetTitle>我的与设置</SheetTitle>
              <SheetDescription className="flex min-w-0 items-center gap-3 pt-2" render={<div />}>
                <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-primary/10 font-semibold text-primary" aria-hidden>
                  {accountName ? Array.from(accountName)[0].toUpperCase() : <UserRoundIcon className="size-4" />}
                </span>
                <span className="min-w-0 break-all">{IS_CLOUD_MODE ? accountName || "当前账号" : "本地单用户模式"}</span>
                <Badge variant="secondary">{IS_CLOUD_MODE ? "云端同步" : "本地模式"}</Badge>
              </SheetDescription>
            </SheetHeader>
            <div className="flex flex-col gap-3 px-4 pb-2">
              <div className="grid gap-1.5">
                <p className="px-1 text-xs font-medium text-muted-foreground">更多功能</p>
                <div className="divide-y overflow-hidden rounded-xl border bg-card">
                  <SheetRow icon={DatabaseIcon} label="交易记录" description="截图导入与买卖流水" onClick={() => selectView("data")} />
                  <SheetRow icon={NotebookPenIcon} label="判断与投资政策" description={dueCount > 0 ? `${dueCount} 条到期复盘` : "记录判断与复盘"} onClick={() => { setOpen(false); openDialog(); }} trailing={dueCount > 0 ? <Badge>{dueCount}</Badge> : undefined} />
                  <SheetRow icon={SlidersHorizontalIcon} label="AI 模型配置" description="AI 渠道、备份与研究设置" onClick={() => selectView("ai-settings")} />
                </div>
              </div>
              <div className="grid gap-1.5">
                <p className="px-1 text-xs font-medium text-muted-foreground">外观与工具</p>
                <div className="divide-y overflow-hidden rounded-xl border bg-card">
                  <SheetRow icon={isDark ? SunIcon : MoonIcon} label="深浅外观" trailing={<span className="text-xs text-muted-foreground">{isDark ? "深色" : "浅色"}</span>} onClick={() => setTheme(isDark ? "light" : "dark")} />
                  <SheetRow icon={RefreshCwIcon} label="刷新行情数据" onClick={() => { onMarketRefresh(); setOpen(false); }} />
                </div>
              </div>
              {IS_CLOUD_MODE && <>
                <Button variant="outline" className="min-h-11 w-full text-destructive hover:bg-destructive/10 hover:text-destructive" onClick={() => void signOut().catch(() => toast.error("退出失败，请重试。"))}><LogOutIcon aria-hidden />退出登录</Button>
                <ComplianceNotice compact />
              </>}
            </div>
          </SheetContent>
        </Sheet>
      </div>
    </nav>
  );
}

function NavLabel({ icon: Icon, label, active, notify }: { icon: LucideIcon; label: string; active: boolean; notify?: boolean }) {
  return <>
    <span className={cn("relative flex h-7 w-12 items-center justify-center rounded-full transition-colors", active ? "bg-primary/12 text-primary" : "text-muted-foreground")} aria-hidden>
      <Icon className="size-4" />
      {notify && <span className="absolute top-1 right-2 size-1.5 rounded-full bg-primary" />}
    </span>
    <span className={cn("text-[11px]", active ? "font-semibold text-primary" : "text-muted-foreground")}>{label}</span>
  </>;
}

function SheetRow({ icon: Icon, label, description, trailing, onClick }: { icon: LucideIcon; label: string; description?: string; trailing?: ReactNode; onClick: () => void }) {
  return <button type="button" className="flex min-h-12 w-full items-center gap-3 px-3.5 py-2.5 text-left transition-colors hover:bg-muted/50 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring active:bg-muted/70" onClick={onClick}>
    <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
    <span className="grid min-w-0 flex-1 gap-0.5"><span className="font-medium">{label}</span>{description && <span className="text-xs text-muted-foreground">{description}</span>}</span>
    {trailing ?? <ChevronRightIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
  </button>;
}
