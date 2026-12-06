"use client";

import * as React from "react";

import { AppSidebar } from "@/components/layout/app-sidebar";
import { MobileBottomNav } from "@/components/layout/mobile-bottom-nav";
import { TopBar } from "@/components/layout/top-bar";
import {
  SidebarInset,
  SidebarProvider,
} from "@/components/ui/sidebar";
import type { PlatformView } from "@/features/platform/types";

export function AppShell({
  activeView,
  onViewChange,
  onMarketRefresh,
  children,
}: {
  activeView: PlatformView;
  onViewChange: (view: PlatformView) => void;
  onMarketRefresh: () => void;
  children: React.ReactNode;
}) {
  const isMarketView = activeView === "overview" || activeView === "market-board";
  return (
    <SidebarProvider defaultOpen>
      <AppSidebar activeView={activeView} onViewChange={onViewChange} />
      <SidebarInset className="min-w-0 overflow-x-clip">
        <TopBar activeView={activeView} onMarketRefresh={onMarketRefresh} />
        <main className={isMarketView ? "min-h-[calc(100svh-3.5rem)] min-w-0 bg-background px-3 pt-3 pb-[calc(5.25rem+env(safe-area-inset-bottom))] sm:px-4 sm:pt-4 md:p-5 xl:p-6" : "min-h-[calc(100svh-3.5rem)] min-w-0 bg-background p-3 pb-[calc(5.25rem+env(safe-area-inset-bottom))] md:p-4"}>
          {children}
        </main>
      </SidebarInset>
      <MobileBottomNav activeView={activeView} onViewChange={onViewChange} onMarketRefresh={onMarketRefresh} />
    </SidebarProvider>
  );
}
