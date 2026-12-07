"use client";

import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import dynamic from "next/dynamic";

import { IS_CLOUD_MODE } from "@/lib/app-mode";
import { AppShell } from "@/components/layout/app-shell";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { DashboardView } from "@/features/platform/views/dashboard-view";
import { TradingDataProvider, TradingSaveStatus } from "@/features/platform/trading-data-context";
import type { PlatformView } from "@/features/platform/types";
import { UserRecordsPanel, UserRecordsProvider } from "@/features/ai-journal/user-records-panel";

const ONBOARDING_STORAGE_KEY = "stock-platform-onboarding-v1";
const ACTIVE_VIEW_STORAGE_KEY = "stock-platform-active-view-v1";
const RESTORABLE_VIEWS: PlatformView[] = [
  "overview",
  "market-board",
  "quant",
  "ai",
  "data",
  "ai-settings",
];

const QuantAnalysisView = dynamic(
  () =>
    import("@/features/quant-analysis/quant-analysis-view").then(
      (mod) => mod.QuantAnalysisView
    ),
  { loading: () => <WorkspaceViewLoading /> }
);
const MarketBoardView = dynamic(
  () => import("@/features/market-board/market-board-view").then((mod) => mod.MarketBoardView),
  { loading: () => <WorkspaceViewLoading /> }
);
const AiAdviceView = dynamic(
  () =>
    import("@/features/platform/views/ai-advice-view").then(
      (mod) => mod.AiAdviceView
    ),
  { loading: () => <WorkspaceViewLoading /> }
);
const DataManagementView = dynamic(
  () =>
    import("@/features/platform/views/data-management-view").then(
      (mod) => mod.DataManagementView
    ),
  { loading: () => <WorkspaceViewLoading /> }
);
const AiModelSettingsView = dynamic(
  () =>
    import("@/features/platform/views/ai-model-settings-view").then(
      (mod) => mod.AiModelSettingsView
    ),
  { loading: () => <WorkspaceViewLoading /> }
);

export function PlatformWorkspace() {
  const queryClient = useQueryClient();
  const [activeView, setActiveView] =
    React.useState<PlatformView>("overview");
  const [marketRefreshKey, setMarketRefreshKey] = React.useState(0);
  const [showOnboarding, setShowOnboarding] = React.useState(false);

  React.useEffect(() => {
    const timer = window.setTimeout(() => {
      const urlView = new URLSearchParams(window.location.search).get("view");
      const storedView = window.localStorage.getItem(ACTIVE_VIEW_STORAGE_KEY);
      const nextView = isPlatformView(urlView) ? urlView : storedView;
      if (isPlatformView(nextView)) setActiveView(nextView);
      setShowOnboarding(
        window.localStorage.getItem(ONBOARDING_STORAGE_KEY) !== "dismissed"
      );
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  const refreshMarketData = React.useCallback(() => {
    setMarketRefreshKey((current) => current + 1);
    queryClient.invalidateQueries({ queryKey: ["signals"] });
    queryClient.invalidateQueries({ queryKey: ["chart"] });
  }, [queryClient]);

  React.useEffect(() => {
    window.scrollTo({ left: 0, top: 0 });
  }, [activeView]);

  const dismissOnboarding = React.useCallback(() => {
    window.localStorage.setItem(ONBOARDING_STORAGE_KEY, "dismissed");
    setShowOnboarding(false);
  }, []);

  const changeActiveView = React.useCallback((view: PlatformView) => {
    window.localStorage.setItem(ACTIVE_VIEW_STORAGE_KEY, view);
    const url = new URL(window.location.href);
    url.searchParams.set("view", view);
    window.history.replaceState({}, "", url);
    setActiveView(view);
  }, []);
  React.useEffect(() => {
    const onPrefill = (event: Event) => {
      const key = (event as CustomEvent<string>).detail;
      if (key) { const url = new URL(window.location.href); url.searchParams.set("instrument", key); window.history.replaceState({}, "", url); }
      changeActiveView("ai");
    };
    window.addEventListener("ai-journal-prefill", onPrefill);
    return () => window.removeEventListener("ai-journal-prefill", onPrefill);
  }, [changeActiveView]);
  React.useEffect(() => {
    const onPrefill = (event: Event) => {
      const key = (event as CustomEvent<string>).detail;
      if (key) { const url = new URL(window.location.href); url.searchParams.set("instrument", key); window.history.replaceState({}, "", url); }
      changeActiveView("quant");
    };
    window.addEventListener("quant-prefill", onPrefill);
    return () => window.removeEventListener("quant-prefill", onPrefill);
  }, [changeActiveView]);

  const openOnboardingView = React.useCallback(
    (view: PlatformView) => {
      dismissOnboarding();
      changeActiveView(view);
    },
    [changeActiveView, dismissOnboarding]
  );
  const handleOnboardingOpenChange = React.useCallback(
    (open: boolean) => {
      if (open) {
        setShowOnboarding(true);
        return;
      }
      dismissOnboarding();
    },
    [dismissOnboarding]
  );

  return (
    <TradingDataProvider>
      <UserRecordsProvider>
        <AppShell
          activeView={activeView}
          onMarketRefresh={refreshMarketData}
          onViewChange={changeActiveView}
        >
          <TradingSaveStatus />
          <UserRecordsPanel activeView={activeView} />
          {activeView === "overview" ? (
            <DashboardView
              marketRefreshKey={marketRefreshKey}
              onNavigate={changeActiveView}
            />
          ) : null}
          {activeView === "market-board" ? (
            <MarketBoardView marketRefreshKey={marketRefreshKey} />
          ) : null}
          {activeView === "quant" ? <QuantAnalysisView /> : null}
          {activeView === "ai" ? (
            <AiAdviceView onNavigate={changeActiveView} />
          ) : null}
          {activeView === "data" ? <DataManagementView /> : null}
          {activeView === "ai-settings" ? <AiModelSettingsView /> : null}
        </AppShell>
        <FirstRunOnboarding
          open={showOnboarding}
          onOpenChange={handleOnboardingOpenChange}
          onDismiss={dismissOnboarding}
          onOpenData={() => openOnboardingView("data")}
          onOpenAiSettings={() => openOnboardingView("ai-settings")}
        />
      </UserRecordsProvider>
    </TradingDataProvider>
  );
}

function FirstRunOnboarding({
  open,
  onOpenChange,
  onDismiss,
  onOpenData,
  onOpenAiSettings,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDismiss: () => void;
  onOpenData: () => void;
  onOpenAiSettings: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>首次使用</DialogTitle>
          <DialogDescription>
            {IS_CLOUD_MODE ? "交易和持仓按账号隔离；你可以手动录入交易，也可以选择截图并在发送前核对。" : <>
            这个工具默认把运行数据保存在本机 storage/local。你可以先用示例数据熟悉界面，
            再通过交易流水或券商截图维护自己的持仓。
            </>}
          </DialogDescription>
        </DialogHeader>
        {IS_CLOUD_MODE ? <div className="grid gap-2 rounded-lg bg-muted/50 p-3 text-sm">
          <div className="font-medium">AI 可选</div>
          <p className="text-muted-foreground">需要时可绑定自己的 AI 渠道。密钥加密保存，截图识别需要支持图片的模型。</p>
        </div> : <div className="grid gap-3 text-sm">
          <div className="rounded-lg bg-muted/50 p-3">
            <div className="font-medium">本地数据</div>
            <div className="mt-1 text-muted-foreground">
              私有状态写入 storage/local/app.db，公开模板保留在 storage/templates。
            </div>
          </div>
          <div className="rounded-lg bg-muted/50 p-3">
            <div className="font-medium">先看演示</div>
            <div className="mt-1 text-muted-foreground">
              没有配置时会使用确定性样例数据，sample 数据不会作为真实交易依据。
            </div>
          </div>
          <div className="rounded-lg bg-muted/50 p-3">
            <div className="font-medium">AI 可选</div>
            <div className="mt-1 text-muted-foreground">
              选择 AI 服务商并填入密钥后，即可使用 AI 日历；截图识别需选择支持图片的模型。
            </div>
          </div>
        </div>}
        <DialogFooter>
          <Button variant="outline" onClick={onOpenAiSettings}>
            配置 AI
          </Button>
          <Button variant="outline" onClick={onOpenData}>
            录入交易
          </Button>
          <Button onClick={onDismiss}>{IS_CLOUD_MODE ? "进入总览" : "先用示例数据"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function WorkspaceViewLoading() {
  return (
    <div className="flex min-h-[calc(100svh-6.5rem)] flex-col gap-3">
      <Skeleton className="h-24 w-full" />
      <Skeleton className="min-h-[420px] w-full flex-1" />
    </div>
  );
}

function isPlatformView(value: string | null): value is PlatformView {
  return RESTORABLE_VIEWS.some((view) => view === value);
}
