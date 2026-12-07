"use client";

import {
  EyeIcon,
  HistoryIcon,
  PencilIcon,
  PlusIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react";
import * as React from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import {
  formatMoney,
  formatShares,
  formatTradeNumberInput,
  parseTradeNumberInput,
  sortTradesNewestFirst,
  todayIsoDate,
  updateTradeCalculation,
  type AssetType,
  type TradeAction,
  type TradeCalculationField,
  type TradeRecord,
} from "@/features/platform/trading-data";
import { useTradingData } from "@/features/platform/trading-data-context";
import { PositionScreenshotImport } from "@/features/platform/views/position-screenshot-import";

type TradeDraft = Omit<TradeRecord, "id" | "shares" | "unitPrice" | "amount"> & {
  shares: string;
  unitPrice: string;
  amount: string;
};
type EntryAction = TradeAction | "仅观察";

const initialTradeDraft: TradeDraft = {
  date: todayIsoDate(),
  ticker: "",
  action: "买入" as TradeAction,
  shares: "",
  unitPrice: "",
  amount: "",
  note: "",
};

export function DataManagementView() {
  const { state, observeTicker, addTrade, updateTrade, removeTrade } = useTradingData();
  const formRef = React.useRef<HTMLDivElement>(null);
  const [tradeDraft, setTradeDraft] = React.useState(initialTradeDraft);
  const [entryAction, setEntryAction] = React.useState<EntryAction>("买入");
  const [assetType, setAssetType] = React.useState<AssetType>("STOCK");
  const [recentTradeFields, setRecentTradeFields] = React.useState<
    TradeCalculationField[]
  >([]);
  const [editingTradeId, setEditingTradeId] = React.useState<string | null>(null);
  const tradeAmount = parseTradeNumberInput(tradeDraft.amount);
  const tradeUnitPrice = parseTradeNumberInput(tradeDraft.unitPrice);
  const tradeShares = parseTradeNumberInput(tradeDraft.shares);
  const isEditingTrade = Boolean(editingTradeId);
  const tradesNewestFirst = React.useMemo(
    () => sortTradesNewestFirst(state.trades),
    [state.trades]
  );

  const resetDraft = () => {
    setTradeDraft(initialTradeDraft);
    setEntryAction("买入");
    setAssetType("STOCK");
    setRecentTradeFields([]);
    setEditingTradeId(null);
  };
  const handleTradeCalculationChange = (
    field: TradeCalculationField,
    value: string
  ) => {
    const result = updateTradeCalculation(
      tradeDraft,
      field,
      value,
      recentTradeFields
    );
    setTradeDraft((current) => ({ ...current, ...result.draft }));
    setRecentTradeFields(result.recentFields);
  };
  const saveEntry = () => {
    if (entryAction === "仅观察") {
      observeTicker(tradeDraft.ticker, assetType);
      resetDraft();
      return;
    }
    const normalizedTradeDraft = {
      ...tradeDraft,
      action: entryAction,
      amount: tradeAmount,
      unitPrice: tradeUnitPrice,
      shares: tradeShares,
    };
    if (editingTradeId) {
      updateTrade(editingTradeId, normalizedTradeDraft, assetType);
    } else {
      addTrade(normalizedTradeDraft, assetType);
    }
    resetDraft();
  };

  function editTrade(trade: TradeRecord, scroll = false) {
    setTradeDraft({ ...trade, shares: formatTradeNumberInput(trade.shares, 6), unitPrice: formatTradeNumberInput(trade.unitPrice), amount: formatTradeNumberInput(trade.amount) });
    setEntryAction(trade.action);
    setAssetType(state.positions.find((position) => position.ticker === trade.ticker)?.assetType ?? "STOCK");
    setRecentTradeFields([]);
    setEditingTradeId(trade.id);
    if (scroll) formRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function deleteTrade(trade: TradeRecord) {
    removeTrade(trade.id);
    if (editingTradeId === trade.id) resetDraft();
  }

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PositionScreenshotImport />
      <Card ref={formRef}>
        <CardHeader className="border-b">
          <CardTitle className="flex items-center gap-2">
            <PlusIcon />
            {isEditingTrade ? "编辑交易" : "手动录入交易"}
          </CardTitle>
          <CardDescription>
            买卖会写入交易流水；仅观察只把标的加入总览
          </CardDescription>
        </CardHeader>
        <CardContent>
          <FieldGroup>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
              <Field>
                <FieldLabel htmlFor="trade-date">日期</FieldLabel>
                <Input
                  id="trade-date"
                  className="h-11 text-base md:h-9 md:text-sm"
                  type="date"
                  value={tradeDraft.date}
                  disabled={entryAction === "仅观察"}
                  onChange={(event) =>
                    setTradeDraft((current) => ({
                      ...current,
                      date: event.target.value,
                    }))
                  }
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="trade-ticker">标的</FieldLabel>
                <Input
                  id="trade-ticker"
                  className="h-11 text-base uppercase md:h-9 md:text-sm"
                  value={tradeDraft.ticker}
                  placeholder="例如 NVDA"
                  onChange={(event) =>
                    setTradeDraft((current) => ({
                      ...current,
                      ticker: event.target.value.toUpperCase(),
                    }))
                  }
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="trade-asset-type">类型</FieldLabel>
                <Select
                  value={assetType}
                  onValueChange={(value) =>
                    setAssetType(value === "ETF" ? "ETF" : "STOCK")
                  }
                >
                  <SelectTrigger id="trade-asset-type" className="w-full text-base data-[size=default]:h-11 md:text-sm md:data-[size=default]:h-9">
                    <SelectValue>{assetType === "ETF" ? "ETF" : "股票"}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="STOCK">股票</SelectItem>
                    <SelectItem value="ETF">ETF</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field>
                <FieldLabel htmlFor="trade-action">动作</FieldLabel>
                <ToggleGroup
                  value={[entryAction]}
                  onValueChange={(value) => {
                    const nextValue = Array.isArray(value) ? value[0] : value;
                    if (nextValue === "买入" || nextValue === "卖出") {
                      setEntryAction(nextValue);
                      setTradeDraft((current) => ({
                        ...current,
                        action: nextValue,
                      }));
                    } else if (nextValue === "仅观察" && !isEditingTrade) {
                      setEntryAction(nextValue);
                    }
                  }}
                  variant="outline"
                  className="w-full flex-wrap sm:w-fit"
                >
                  <ToggleGroupItem
                    value="买入"
                    aria-label="买入"
                    className="min-h-11 flex-1 sm:flex-initial md:min-h-9 data-[state=on]:border-trade-buy/30 data-[state=on]:bg-trade-buy/10 data-[state=on]:text-trade-buy data-[state=on]:hover:bg-trade-buy/15"
                  >
                    买入
                  </ToggleGroupItem>
                  <ToggleGroupItem
                    value="卖出"
                    aria-label="卖出"
                    className="min-h-11 flex-1 sm:flex-initial md:min-h-9 data-[state=on]:border-trade-sell/30 data-[state=on]:bg-trade-sell/10 data-[state=on]:text-trade-sell data-[state=on]:hover:bg-trade-sell/15"
                  >
                    卖出
                  </ToggleGroupItem>
                  {!isEditingTrade ? (
                    <ToggleGroupItem
                      value="仅观察"
                      aria-label="仅观察"
                      className="min-h-11 flex-1 sm:flex-initial md:min-h-9"
                    >
                      <EyeIcon data-icon="inline-start" />
                      仅观察
                    </ToggleGroupItem>
                  ) : null}
                </ToggleGroup>
              </Field>
              <Field>
                <FieldLabel htmlFor="trade-amount">交易金额</FieldLabel>
                <Input
                  id="trade-amount"
                  className="h-11 text-base md:h-9 md:text-sm"
                  type="number"
                  inputMode="decimal"
                  min="0"
                  step="0.0001"
                  value={tradeDraft.amount}
                  disabled={entryAction === "仅观察"}
                  onChange={(event) =>
                    handleTradeCalculationChange("amount", event.target.value)
                  }
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="trade-unit-price">单支成本</FieldLabel>
                <Input
                  id="trade-unit-price"
                  className="h-11 text-base md:h-9 md:text-sm"
                  type="number"
                  inputMode="decimal"
                  min="0"
                  step="0.0001"
                  value={tradeDraft.unitPrice}
                  disabled={entryAction === "仅观察"}
                  onChange={(event) =>
                    handleTradeCalculationChange("unitPrice", event.target.value)
                  }
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="trade-shares">股数</FieldLabel>
                <Input
                  id="trade-shares"
                  className="h-11 text-base md:h-9 md:text-sm"
                  type="number"
                  inputMode="decimal"
                  min="0"
                  step="0.000001"
                  value={tradeDraft.shares}
                  disabled={entryAction === "仅观察"}
                  onChange={(event) =>
                    handleTradeCalculationChange("shares", event.target.value)
                  }
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="trade-note">备注</FieldLabel>
                <Input
                  id="trade-note"
                  className="h-11 text-base md:h-9 md:text-sm"
                  value={tradeDraft.note}
                  disabled={entryAction === "仅观察"}
                  onChange={(event) =>
                    setTradeDraft((current) => ({
                      ...current,
                      note: event.target.value,
                    }))
                  }
                />
              </Field>
            </div>
            <div className="flex flex-wrap justify-end gap-2">
              {isEditingTrade ? (
                <Button variant="outline" className="min-h-11 sm:min-h-9" onClick={resetDraft}>
                  <XIcon data-icon="inline-start" />
                  取消编辑
                </Button>
              ) : null}
              <Button
                className="min-h-11 w-full sm:min-h-9 sm:w-auto"
                onClick={saveEntry}
                disabled={
                  !tradeDraft.ticker.trim() ||
                  (entryAction !== "仅观察" &&
                    (tradeAmount <= 0 ||
                      tradeUnitPrice <= 0 ||
                      tradeShares <= 0))
                }
              >
                {entryAction === "仅观察" ? (
                  <EyeIcon data-icon="inline-start" />
                ) : (
                  <PlusIcon data-icon="inline-start" />
                )}
                {entryAction === "仅观察"
                  ? "加入总览"
                  : isEditingTrade
                    ? "保存修改"
                    : "添加流水"}
              </Button>
            </div>
          </FieldGroup>
        </CardContent>
      </Card>
      <Card>
        <CardHeader className="border-b">
          <CardTitle className="flex items-center gap-2">
            <HistoryIcon />
            交易流水
          </CardTitle>
          <CardDescription>所有持仓数量与成本均由这里的买卖记录计算</CardDescription>
          <CardAction>
            <Badge variant="secondary" className="tabular-nums">{tradesNewestFirst.length} 笔</Badge>
          </CardAction>
        </CardHeader>
        <CardContent className="min-w-0">
          <ul aria-label="交易流水卡片" className="grid gap-3 md:hidden">
            {tradesNewestFirst.map((trade) => (
              <li key={trade.id} className="grid min-w-0 gap-2.5 rounded-lg border bg-card p-3 text-sm">
                <div className="flex items-start justify-between gap-2">
                  <div className="grid min-w-0 justify-items-start gap-1">
                    <div className="flex items-center gap-2">
                      <strong className="break-all">{trade.ticker}</strong>
                      <Badge variant={trade.action === "买入" ? "buy" : "sell"}>{trade.action}</Badge>
                    </div>
                    <time className="text-xs text-muted-foreground">{trade.date}</time>
                  </div>
                  <strong className="min-w-0 break-all text-right text-base tabular-nums">{formatMoney(trade.amount)}</strong>
                </div>
                <p className="text-xs text-muted-foreground tabular-nums">股数 {formatShares(trade.shares)} · 单支成本 {formatMoney(trade.unitPrice)}</p>
                {trade.note && <p className="break-words text-xs text-muted-foreground">备注：{trade.note}</p>}
                <div className="flex flex-wrap justify-end gap-2 border-t pt-2.5">
                  <Button variant="outline" className="min-h-11" onClick={() => editTrade(trade, true)}><PencilIcon />编辑</Button>
                  <Button variant="ghost" className="min-h-11 text-muted-foreground hover:text-destructive" onClick={() => deleteTrade(trade)}><Trash2Icon />删除</Button>
                </div>
              </li>
            ))}
            {!tradesNewestFirst.length && <li className="p-3 text-center text-sm text-muted-foreground">暂无交易流水。</li>}
          </ul>
          <div className="hidden overflow-x-auto md:block">
          <Table className="min-w-[780px]">
            <TableHeader>
              <TableRow>
                <TableHead>日期</TableHead>
                <TableHead>标的</TableHead>
                <TableHead>动作</TableHead>
                <TableHead className="text-right">股数</TableHead>
                <TableHead className="text-right">单支成本</TableHead>
                <TableHead className="text-right">金额</TableHead>
                <TableHead>备注</TableHead>
                <TableHead className="text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {tradesNewestFirst.map((trade) => (
                <TableRow key={trade.id}>
                  <TableCell>{trade.date}</TableCell>
                  <TableCell className="font-medium">{trade.ticker}</TableCell>
                  <TableCell>
                    <Badge variant={trade.action === "买入" ? "buy" : "sell"}>
                      {trade.action}
                    </Badge>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatShares(trade.shares)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatMoney(trade.unitPrice)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatMoney(trade.amount)}
                  </TableCell>
                  <TableCell className="max-w-56 truncate">
                    {trade.note || "--"}
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex justify-end gap-1">
                      <Button
                        variant="outline"
                        size="icon-sm"
                        onClick={() => editTrade(trade)}
                      >
                        <PencilIcon />
                        <span className="sr-only">编辑流水</span>
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        onClick={() => deleteTrade(trade)}
                      >
                        <Trash2Icon />
                        <span className="sr-only">删除流水</span>
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              ))}
              {!state.trades.length ? (
                <TableRow>
                  <TableCell colSpan={8} className="h-24 text-center text-muted-foreground">
                    暂无交易流水。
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
