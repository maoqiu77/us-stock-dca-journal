"use client";

import { useState } from "react";
import { UserRoundIcon } from "lucide-react";
import { useTheme } from "next-themes";
import { toast } from "sonner";
import { ComplianceNotice } from "@/components/compliance-notice";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { useAuth } from "@/features/auth/auth-context";
import { getPlatformViewMeta, type PlatformView } from "@/features/platform/types";
import { IS_CLOUD_MODE } from "@/lib/app-mode";

const primaryViews = ["overview", "market-board", "ai", "quant"] as const;
const navButton = "min-h-14 min-w-0 flex-col gap-1 rounded-none px-0 text-xs";

export function MobileBottomNav({ activeView, onViewChange, onMarketRefresh }: {
  activeView: PlatformView;
  onViewChange: (view: PlatformView) => void;
  onMarketRefresh: () => void;
}) {
  const [open, setOpen] = useState(false);
  const { user, signOut } = useAuth();
  const { resolvedTheme, setTheme } = useTheme();
  const inSettings = activeView === "data" || activeView === "ai-settings";
  return (
    <nav aria-label="移动导航" className="fixed inset-x-0 bottom-0 z-40 border-t bg-background/95 pr-[env(safe-area-inset-right)] pb-[env(safe-area-inset-bottom)] pl-[env(safe-area-inset-left)] backdrop-blur-sm md:hidden">
      <div className="grid grid-cols-5">
        {primaryViews.map((view) => {
          const { title, icon: Icon } = getPlatformViewMeta(view);
          return <Button key={view} variant={activeView === view ? "secondary" : "ghost"} className={navButton}
            aria-current={activeView === view ? "page" : undefined} onClick={() => onViewChange(view)}>
            <Icon aria-hidden />{view === "quant" ? "量化" : title}
          </Button>;
        })}
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetTrigger render={<Button className={navButton} variant={inSettings ? "secondary" : "ghost"} />}>
            <UserRoundIcon aria-hidden />我的
          </SheetTrigger>
          <SheetContent side="bottom" className="max-h-[90dvh] overflow-y-auto rounded-t-xl pb-[calc(1rem+env(safe-area-inset-bottom))] md:hidden">
            <SheetHeader className="pr-12">
              <SheetTitle>我的与设置</SheetTitle>
              <SheetDescription className="break-all">{IS_CLOUD_MODE ? user?.email ?? user?.displayName ?? "当前账号" : "本地单用户模式"}</SheetDescription>
            </SheetHeader>
            <div className="grid gap-2 px-4">
              {IS_CLOUD_MODE && <Badge variant="secondary">按账号隔离</Badge>}
              {([ ["data", "截图导入与交易流水"], ["ai-settings", "AI 渠道、研究数据与设置"] ] as const).map(([view, description]) => (
                <Button key={view} variant="outline" className="min-h-11 justify-between whitespace-normal" onClick={() => { onViewChange(view); setOpen(false); }}>
                  {getPlatformViewMeta(view).title}<span className="text-xs text-muted-foreground">{description}</span>
                </Button>
              ))}
              <div className="grid grid-cols-2 gap-2">
                <Button variant="outline" className="min-h-11" onClick={() => { onMarketRefresh(); setOpen(false); }}>刷新行情</Button>
                <Button variant="outline" className="min-h-11" onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}>切换深浅主题</Button>
              </div>
              {IS_CLOUD_MODE && <>
                <Button variant="outline" className="min-h-11" onClick={() => void signOut().catch(() => toast.error("退出失败，请重试。"))}>退出登录</Button>
                <ComplianceNotice compact />
              </>}
            </div>
          </SheetContent>
        </Sheet>
      </div>
    </nav>
  );
}
