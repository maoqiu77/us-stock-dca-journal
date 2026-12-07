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
        <TopBar activeView={activeView} onViewChange={onViewChange} onMarketRefresh={onMarketRefresh} />
        <main className={isMarketView ? "min-h-[calc(100svh-3.5rem)] min-w-0 bg-background px-3.5 pt-4 pb-[calc(5.25rem+env(safe-area-inset-bottom))] sm:px-5 md:p-6" : "min-h-[calc(100svh-3.5rem)] min-w-0 bg-background px-3.5 pt-4 pb-[calc(5.25rem+env(safe-area-inset-bottom))] sm:px-5 md:p-5"}>
          {children}
        </main>
      </SidebarInset>
      <MobileBottomNav activeView={activeView} onViewChange={onViewChange} onMarketRefresh={onMarketRefresh} />
    </SidebarProvider>
  );
}
