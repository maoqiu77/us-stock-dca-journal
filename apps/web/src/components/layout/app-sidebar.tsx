"use client";

import { IS_CLOUD_MODE } from "@/lib/app-mode";
import { CandlestickChartIcon } from "lucide-react";

import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  useSidebar,
} from "@/components/ui/sidebar";
import {
  platformNavItems,
  type PlatformView,
} from "@/features/platform/types";

export function AppSidebar({
  activeView,
  onViewChange,
}: {
  activeView: PlatformView;
  onViewChange: (view: PlatformView) => void;
}) {
  const { isMobile, setOpenMobile } = useSidebar();
  if (isMobile) return null;
  const selectView = (view: PlatformView) => {
    onViewChange(view);
    setOpenMobile(false);
  };

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton size="lg" onClick={() => selectView("overview")} aria-label="持仓手记 · 返回总览">
              <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground group-data-[collapsible=icon]:size-6"><CandlestickChartIcon className="size-4" aria-hidden /></div>
              <div className="grid flex-1 text-left text-sm leading-tight">
                <span className="truncate font-semibold tracking-tight">持仓手记</span>
                <span className="truncate text-xs text-muted-foreground">
                  {IS_CLOUD_MODE ? "云端投资手记" : "本地投资手记"}
                </span>
              </div>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel>功能</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>
              {platformNavItems.map((item) => (
                <SidebarMenuItem key={item.title}>
                  <SidebarMenuButton
                    isActive={activeView === item.id}
                    onClick={() => selectView(item.id)}
                  >
                    <item.icon />
                    <span>{item.title}</span>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ))}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
      <SidebarRail />
    </Sidebar>
  );
}
