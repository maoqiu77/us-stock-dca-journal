"use client";

import { useState } from "react";
import {
  ActivityIcon,
  BotIcon,
  GlobeIcon,
  PlusCircleIcon,
  Trash2Icon,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  CardAction,
} from "@/components/ui/card";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatPrice } from "@/features/charts/format";
import { OverviewPanel } from "@/features/charts/overview-panel";
import { useQuotesQuery } from "@/features/charts/queries";
import type { SignalRow } from "@/features/platform/api";
import { useSignalsQuery } from "@/features/platform/queries";
import {
  comparePositionReturnsDescending,
  calculateHoldingValuation,
  formatMoney,
  formatRatio,
  formatShares,
  uniqueTickers,
  type ValuationObservation,
} from "@/features/platform/trading-data";
import { useTradingData } from "@/features/platform/trading-data-context";
import type { PlatformView } from "@/features/platform/types";

export function DashboardView({
  marketRefreshKey = 0,
  onNavigate,
}: {
  marketRefreshKey?: number;
  onNavigate?: (view: PlatformView) => void;
}) {
  const [positionFilter, setPositionFilter] = useState("all");
  const signalsQuery = useSignalsQuery();
  const signals = signalsQuery.data ?? [];
  const { state, derivedPositions, removePosition, storageStatus } = useTradingData();
  const heldPositions = derivedPositions.filter((position) => position.shares > 0);
  const tickers = uniqueTickers([
    ...state.stockPool,
    ...heldPositions.map((position) => position.ticker),
  ]);
  const quotesQuery = useQuotesQuery(tickers, marketRefreshKey);
  const quotes = quotesQuery.data ?? [];
  const priceByTicker = new Map(
    quotes
      .filter((quote) => quote.source !== "sample" && finiteNumber(quote.price) !== undefined)
      .map((quote) => [quote.ticker, quote.price])
  );
  const signalByTicker = new Map(signals.map((signal) => [signal.ticker, signal]));
  const valuationObservations = new Map<string, ValuationObservation>(
    quotes.map((quote) => [quote.ticker, {
      price: quote.price,
      previousClose: quote.previousClose,
      change: quote.change,
      source: quote.source,
      status: quote.status,
    }])
  );
  for (const signal of signals) {
    const signalPrice =
      signal.source === "sample" ? undefined : finiteNumber(signal.current_price);
    if (signalPrice !== undefined && !valuationObservations.has(signal.ticker)) {
      valuationObservations.set(signal.ticker, {
        price: signalPrice,
        previousClose: null,
        change: null,
        source: signal.source,
        status: signal.source === "unavailable" ? "unavailable" : "available",
      });
    }
  }
  const valuation = calculateHoldingValuation(
    heldPositions,
    valuationObservations,
    state.account.baseCurrency,
  );
  const holdingPnlRatio =
    valuation.unrealizedPnl !== null && valuation.unrealizedCovered > 0
      ? valuation.unrealizedPnl /
        heldPositions
          .filter((position) => {
            const observation = valuationObservations.get(position.ticker);
            return Boolean(
              finiteNumber(observation?.price) !== undefined &&
                observation?.source !== "sample" &&
                observation?.status !== "unavailable" &&
                observation?.status !== "missing" &&
                Number.isFinite(position.holdingCost),
            );
          })
          .reduce((total, position) => total + position.holdingCost, 0)
      : null;
  const statusRows = derivedPositions
    .filter((position) => positionFilter === "all" || (positionFilter === "held" ? position.shares > 0 : position.shares <= 0))
    .map((position) => {
      const signal = signalByTicker.get(position.ticker);
      const realSignal = signal?.source === "sample" ? undefined : signal;
      const quotePrice = priceByTicker.get(position.ticker);
      const price = quotePrice ?? finiteNumber(realSignal?.current_price);
      const isHeld = position.shares > 0;
      const marketValue = price !== undefined ? position.shares * price : undefined;
      const pnl = isHeld && marketValue !== undefined ? marketValue - position.holdingCost : undefined;
      const returnFromCost =
        pnl !== undefined && position.holdingCost > 0
          ? pnl / position.holdingCost
          : undefined;

      return {
        position,
        realSignal,
        price,
        pnl,
        returnFromCost,
        isHeld,
      };
    })
    .sort((first, second) =>
      comparePositionReturnsDescending(first.returnFromCost, second.returnFromCost)
    );

  const emptyMessage = positionFilter === "all" ? "暂无跟踪标的，请到交易记录录入交易或选择仅观察。" : positionFilter === "held" ? "暂无持仓，可到交易记录录入交易。" : "暂无仅观察标的。";
  const showQuickStart = storageStatus !== "loading" && derivedPositions.length === 0;
  const marketCoverage = partialCoverage(
    valuation.marketValueCovered,
    valuation.marketValueTotal,
    "个持仓有可用报价"
  );
  const pnlCoverage = partialCoverage(
    valuation.unrealizedCovered,
    valuation.unrealizedTotal,
    "个持仓同时有报价和成本"
  );
  const dayChangeCoverage = partialCoverage(
    valuation.dayChangeCovered,
    valuation.dayChangeTotal,
    "个持仓有昨收基准"
  );

  return (
    <div className="flex min-w-0 flex-col gap-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">资产总览</h1>
        <p className="mt-1 text-sm text-muted-foreground">当前持仓表现与关注标的，一目了然。</p>
      </div>
      {showQuickStart ? (
        <Card className="border-primary/20 bg-primary/[0.02] shadow-xs">
          <CardHeader className="gap-1">
            <CardTitle className="text-base">开始记录你的持仓</CardTitle>
            <CardDescription>
              还没有持仓或观察标的。先录入第一笔交易或导入券商截图，总览会自动汇总盈亏与技术指标。
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2.5">
            <Button
              className="min-h-11 sm:min-h-9"
              onClick={() => onNavigate?.("data")}
            >
              <PlusCircleIcon data-icon="inline-start" />
              交易记录 / 截图导入
            </Button>
            <Button
              variant="outline"
              className="min-h-11 sm:min-h-9"
              onClick={() => onNavigate?.("ai-settings")}
            >
              <BotIcon data-icon="inline-start" />
              AI 模型配置
            </Button>
            <Button
              variant="outline"
              className="min-h-11 sm:min-h-9"
              onClick={() => onNavigate?.("market-board")}
            >
              <GlobeIcon data-icon="inline-start" />
              多市场看板
            </Button>
          </CardContent>
        </Card>
      ) : null}
      {quotesQuery.isLoading ? (
        <Skeleton className="h-40 w-full" />
      ) : (
        <OverviewPanel
          holdingValue={valuation.marketValue}
          holdingPnl={valuation.unrealizedPnl}
          holdingPnlRatio={holdingPnlRatio}
          holdingDayChange={valuation.dayChange}
          marketCoverage={marketCoverage}
          pnlCoverage={pnlCoverage}
          dayChangeCoverage={dayChangeCoverage}
        />
      )}
      <Card className="gap-0 pb-0 shadow-xs ring-border">
        <CardHeader className="gap-1 border-b pb-4 max-sm:flex max-sm:flex-col max-sm:gap-3">
          <CardTitle className="flex items-center gap-2 font-semibold">
            <ActivityIcon className="size-4 text-primary" />
            标的状态
          </CardTitle>
          <CardDescription className="text-[13px]">
            {heldPositions.length} 个持仓 · {derivedPositions.length - heldPositions.length} 个观察 · 按持仓收益率排序
          </CardDescription>
          <CardAction className="max-sm:w-full max-sm:self-stretch">
            <Tabs value={positionFilter} onValueChange={setPositionFilter}>
              <TabsList aria-label="筛选标的" className="w-full sm:w-auto">
                <TabsTrigger value="all" className="px-3 data-active:text-primary">全部</TabsTrigger>
                <TabsTrigger value="held" className="px-3 data-active:text-primary">已持仓</TabsTrigger>
                <TabsTrigger value="watching" className="px-3 data-active:text-primary">仅观察</TabsTrigger>
              </TabsList>
            </Tabs>
          </CardAction>
        </CardHeader>
        <CardContent className="min-w-0 px-0">
          <ul aria-label="标的卡片" className="grid gap-3 p-3 md:hidden">
            {statusRows.map(({ position, realSignal, price, pnl, returnFromCost, isHeld }) => (
              <li key={position.ticker} className="grid min-w-0 gap-3 rounded-lg border bg-card p-3">
                <div className="flex min-w-0 items-start justify-between gap-2">
                  <div className="grid min-w-0 gap-1">
                    <strong className="break-all">{position.ticker}</strong>
                    <span className="text-xs text-muted-foreground">{position.assetType === "ETF" ? "ETF" : "股票"} · {isHeld ? "持仓" : "观察"}</span>
                    <Badge variant={signalVariant(realSignal?.status)}>{realSignal?.status ?? "等待真实行情"}</Badge>
                  </div>
                  <div className="grid min-w-0 justify-items-end gap-1 text-right">
                    <span className="break-all font-semibold tabular-nums">{formatMoney(price)}</span>
                    {isHeld && price === undefined && <span className="text-xs text-muted-foreground">无真实报价，未计入估值</span>}
                    {!isHeld && <Button variant="ghost" size="icon-sm" className="size-11 text-muted-foreground hover:text-destructive" aria-label={`删除观察标的 ${position.ticker}`} onClick={() => removePosition(position.ticker)}><Trash2Icon /></Button>}
                  </div>
                </div>
                {isHeld && <dl className="grid grid-cols-2 gap-2 border-t pt-3 text-sm">
                  <div className="min-w-0"><dt className="text-xs text-muted-foreground">持仓成本</dt><dd className="break-all tabular-nums">{formatMoney(position.holdingCost)}</dd><dd className="text-xs text-muted-foreground">{formatShares(position.shares)} 股 × {formatMoney(position.costBasis)}</dd></div>
                  <div className="min-w-0 text-right"><dt className="text-xs text-muted-foreground">市值</dt><dd className="break-all font-semibold tabular-nums">{formatMoney(price === undefined ? undefined : position.shares * price)}</dd><dt className="text-xs text-muted-foreground">浮动盈亏</dt><dd className={`${signedCellClass(pnl)} break-all font-semibold`}>{formatMoney(pnl)} · {formatRatio(returnFromCost)}</dd></div>
                </dl>}
                <div className="grid gap-1 border-t pt-2 text-xs text-muted-foreground">
                  <span>MA {maLine(realSignal)}</span><span>RSI {numberLabel(realSignal?.rsi, 1)} / 52 周回撤 {formatRatio(realSignal?.drawdown252 ?? realSignal?.drawdown)}</span>
                  {realSignal?.action && <span>{realSignal.action}</span>}
                </div>
              </li>
            ))}
            {!statusRows.length && <li className="p-3 text-center text-sm text-muted-foreground">{emptyMessage}</li>}
          </ul>
          <div className="hidden overflow-x-auto md:block">
          <p className="px-4 py-2 text-xs text-muted-foreground lg:hidden">左右滑动查看完整持仓与技术指标</p>
          <Table className="min-w-[880px] [&_td]:px-4 [&_td]:py-3 [&_th]:px-4">
            <TableHeader className="bg-muted/60 [&_th]:text-[13px] [&_th]:text-muted-foreground">
              <TableRow>
                <TableHead>标的</TableHead>
                <TableHead className="text-right">现价</TableHead>
                <TableHead className="text-right">持仓成本</TableHead>
                <TableHead className="text-right">盈亏</TableHead>
                <TableHead className="text-right">技术指标</TableHead>
                <TableHead>技术状态</TableHead>
                <TableHead className="w-12"><span className="sr-only">删除观察标的</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {statusRows.map(
                ({ position, realSignal, price, pnl, returnFromCost, isHeld }) => (
                  <TableRow key={position.ticker}>
                    <TableCell>
                      <div className="flex flex-col gap-1">
                        <span className="text-[15px] font-semibold">{position.ticker}</span>
                        <span className="text-xs text-muted-foreground">{position.assetType === "ETF" ? "ETF" : "股票"} · {isHeld ? "持仓" : "观察"}</span>
                      </div>
                    </TableCell>
                    <TableCell className="text-right text-[15px] font-medium tabular-nums">
                      <div>{formatMoney(price)}</div>
                      {price === undefined && isHeld ? <div className="text-xs text-muted-foreground">真实报价不可用，未计入估值</div> : null}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {isHeld ? (
                        <>
                          <div>{formatMoney(position.holdingCost)}</div>
                          <div className="mt-1 text-[13px] text-muted-foreground">
                            {formatShares(position.shares)} 股 x {formatMoney(position.costBasis)}
                          </div>
                        </>
                      ) : (
                        <span className="text-muted-foreground">未持仓</span>
                      )}
                    </TableCell>
                    <TableCell className={signedCellClass(pnl)}>
                      {isHeld ? <><div className="text-[15px] font-semibold">{formatMoney(pnl)}</div><div className="mt-1 text-[13px]">{formatRatio(returnFromCost)}</div></> : "--"}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      <div className="text-[13px]"><span className="text-muted-foreground">MA</span> {maLine(realSignal)}</div>
                      <div className="mt-1 text-[13px] text-muted-foreground">
                        RSI {numberLabel(realSignal?.rsi, 1)} / 52 周回撤{" "}
                        {formatRatio(realSignal?.drawdown252 ?? realSignal?.drawdown)}
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-col gap-1">
                        <Badge variant={signalVariant(realSignal?.status)} className={realSignal?.status === "趋势偏强" ? "border-transparent bg-primary/8 text-primary" : "bg-muted/50 text-muted-foreground"}>
                          {realSignal?.status ?? "等待真实行情"}
                        </Badge>
                        <span className="max-w-64 text-[13px] text-muted-foreground">
                          {realSignal?.action ?? "缺少可核实行情，未参与估值和信号计算"}
                        </span>
                      </div>
                    </TableCell>
                    <TableCell>
                      {!isHeld ? (
                        <Button variant="ghost" size="icon-sm" className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive" onClick={() => removePosition(position.ticker)} aria-label={`删除观察标的 ${position.ticker}`} title={`从总览删除 ${position.ticker}`}>
                          <Trash2Icon className="size-3.5" />
                        </Button>
                      ) : null}
                    </TableCell>
                  </TableRow>
                )
              )}
              {!statusRows.length ? (
                <TableRow>
                  <TableCell colSpan={7} className="h-24 text-center text-muted-foreground">
                    {emptyMessage}
                  </TableCell>
                </TableRow>
              ) : null}
            </TableBody>
          </Table>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

function partialCoverage(covered: number, total: number, suffix: string) {
  if (total <= 0 || covered >= total) {
    return undefined;
  }
  return `${covered}/${total} ${suffix}`;
}

function maLine(signal?: SignalRow) {
  if (!signal) {
    return "--";
  }
  return [signal.ma20, signal.ma60, signal.ma120]
    .map((value) => formatPrice(value ?? undefined))
    .join(" / ");
}

function numberLabel(value?: number | null, digits = 2) {
  if (value === undefined || value === null || Number.isNaN(value)) {
    return "--";
  }
  return value.toFixed(digits);
}

function finiteNumber(value?: number | null) {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function signedCellClass(value?: number) {
  if (!value) {
    return "text-right tabular-nums text-muted-foreground";
  }
  return value > 0
    ? "text-right tabular-nums text-price-up"
    : "text-right tabular-nums text-price-down";
}

function signalVariant(status?: string): "secondary" | "outline" {
  if (!status) {
    return "outline";
  }
  return status === "趋势偏强" ? "secondary" : "outline";
}
