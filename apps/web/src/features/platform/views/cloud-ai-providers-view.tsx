"use client";

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import {
  createCloudAiProvider, deleteCloudAiProvider, fetchCloudAiProviders, fetchCloudAiRouting, saveCloudAiRouting,
  testCloudAiProvider, updateCloudAiProvider, type CloudAiProvider, type CloudAiRouting, type CloudAiSlot,
  type CloudAiProviderConfig, type CloudAiPreset, type CloudApiFormat,
} from "@/features/platform/api";

const formats: Record<CloudApiFormat, string> = {
  openai_compatible: "OpenAI 兼容", anthropic: "Anthropic 原生", gemini: "Gemini 原生",
};
const slots: { id: CloudAiSlot; label: string }[] = [
  { id: "chat", label: "AI 日历与对话" }, { id: "vision", label: "持仓截图识别" },
  { id: "quant", label: "量化主分析" }, { id: "quant_fast", label: "量化轻量总结" },
];
const capabilityLabels = { vision: "图片识别", json_mode: "JSON 输出", reasoning: "推理模型" } as const;
const capabilities = Object.keys(capabilityLabels) as (keyof typeof capabilityLabels)[];
const empty: CloudAiProviderConfig = {
  display_name: "", preset_vendor: "custom", api_format: "openai_compatible", base_url: "", default_model: "",
  available_models: [], capabilities: { vision: false, json_mode: true, reasoning: false }, max_concurrency: 3, is_active: true,
};

type Status = { message: string; ok: boolean };
const errorStatus = (error: unknown): Status => ({ ok: false, message: error instanceof Error ? error.message : "操作失败，请重试。" });

export function CloudAiProvidersView() {
  const queryClient = useQueryClient();
  const channels = useQuery({ queryKey: ["ai-providers"], queryFn: fetchCloudAiProviders });
  const routing = useQuery({ queryKey: ["ai-routing"], queryFn: fetchCloudAiRouting });
  const [editor, setEditor] = useState<CloudAiProvider | "new" | null>(null);
  const [deleting, setDeleting] = useState<CloudAiProvider | null>(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<Status>();
  const [routingDraft, setRoutingDraft] = useState<CloudAiRouting>();
  const selectedRouting = routingDraft ?? routing.data;
  const items = channels.data?.items ?? [];

  async function refresh() {
    setRoutingDraft(undefined);
    await Promise.all(["ai-providers", "ai-routing", "ai-settings", "ai-journal-agent-capabilities"].map((key) =>
      queryClient.invalidateQueries({ queryKey: [key] }),
    ));
  }

  async function perform(action: () => Promise<Status>) {
    setBusy(true);
    setStatus(undefined);
    try { setStatus(await action()); } catch (error) { setStatus(errorStatus(error)); } finally { setBusy(false); }
  }

  return <div className="grid gap-3">
    <Alert><AlertDescription>密钥在云端加密保存，只显示掩码。渠道必须使用公网 HTTPS。发起 AI 请求时，所选渠道会收到本次请求需要的数据。</AlertDescription></Alert>
    <Card>
      <CardHeader>
        <CardTitle>AI 渠道</CardTitle>
        <CardDescription>绑定你自己的 API Key，支持 OpenAI 兼容、Anthropic 与 Gemini 协议</CardDescription>
        <CardAction><Button className="min-h-11 md:min-h-8" disabled={!channels.data || busy} onClick={() => setEditor("new")}>新增渠道</Button></CardAction>
      </CardHeader>
      <CardContent className="grid gap-3">
        {channels.isError && <Button variant="outline" className="min-h-11 md:min-h-9" onClick={() => void channels.refetch()}>渠道加载失败，重试</Button>}
        {channels.isPending && <p role="status">正在加载渠道…</p>}
        {channels.data && items.length === 0 && (
          <div className="grid gap-3 rounded-lg border bg-muted/20 p-4">
            <div className="grid gap-1">
              <p className="text-sm font-medium">3 步完成自带模型（BYOK）配置</p>
              <p className="text-xs text-muted-foreground">添加至少一个渠道后，AI 日历、持仓截图识别与云端量化分析即可立即使用。</p>
            </div>
            <ol className="grid gap-2 text-sm text-muted-foreground">
              <li className="flex items-start gap-2.5">
                <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary">1</span>
                <span><strong className="font-medium text-foreground">选择服务商预设并填入密钥</strong>：支持 DeepSeek、Kimi、GLM、通义千问、OpenAI、Claude、Gemini 或自定义中转地址。</span>
              </li>
              <li className="flex items-start gap-2.5">
                <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary">2</span>
                <span><strong className="font-medium text-foreground">测试连接并保存</strong>：先验证地址与模型可用性；如需识别券商持仓截图，请勾选「图片识别」。</span>
              </li>
              <li className="flex items-start gap-2.5">
                <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary">3</span>
                <span><strong className="font-medium text-foreground">默认自动路由</strong>：保存后无需额外配置即可开始使用；需要时再按场景分别指定不同模型。</span>
              </li>
            </ol>
            <div>
              <Button className="min-h-11 w-full sm:w-fit md:min-h-9" disabled={busy} onClick={() => setEditor("new")}>
                立即添加第一个 AI 渠道
              </Button>
            </div>
          </div>
        )}
        {items.map((channel) => <div key={channel.id} className="grid gap-3 rounded-lg border p-3">
          <div className="grid gap-1">
            <p className="font-medium">{channel.display_name} <Badge variant="secondary">{channel.is_active ? "已启用" : "已停用"}</Badge></p>
            <p className="break-all text-sm text-muted-foreground">{formats[channel.api_format]} · {channel.default_model} · {channel.api_key_mask || "无密钥"}</p>
            <p className="break-all text-xs text-muted-foreground">{channel.base_url} · 并发 {channel.max_concurrency}</p>
            <div className="flex flex-wrap gap-1">{capabilities.filter((key) => channel.capabilities[key]).map((key) => <Badge key={key} variant="outline">{capabilityLabels[key]}</Badge>)}</div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" className="min-h-11 md:min-h-8" disabled={busy || !channel.api_key_mask} onClick={() => void perform(async () => {
              const result = await testCloudAiProvider({ provider_id: channel.id });
              return { ok: result.ok, message: `${channel.display_name} · ${result.message}（${result.latency_ms} ms）` };
            })}>测试连接</Button>
            <Button variant="outline" className="min-h-11 md:min-h-8" disabled={busy} onClick={() => setEditor(channel)}>编辑</Button>
            <Button variant="ghost" className="min-h-11 md:min-h-8" disabled={busy} onClick={() => setDeleting(channel)}>删除</Button>
          </div>
        </div>)}
        {status && <Feedback status={status} />}
      </CardContent>
    </Card>
    <Card>
      <CardHeader>
        <CardTitle>场景路由</CardTitle>
        <CardDescription>
          {items.length > 0
            ? "自动选择会使用可用渠道，截图仅使用支持图片的渠道。量化任务会使用所选渠道在云端后台运行。"
            : "添加首个 AI 渠道后，将在此解锁各业务场景的独立渠道与模型分配。"}
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-3">
        {routing.isError && <Button variant="outline" className="min-h-11 md:min-h-9" onClick={() => void routing.refetch()}>路由加载失败，重试</Button>}
        {items.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            当前尚无已配置渠道，系统会在你添加渠道后默认启用自动选择。
          </p>
        ) : null}
        {items.length > 0 && selectedRouting && slots.map(({ id, label }) => {
          const providerField = `${id}_provider_id` as const;
          const modelField = `${id}_model` as const;
          const selectedProviderId = selectedRouting[providerField];
          const selectedProvider = selectedProviderId
            ? items.find((item) => item.id === selectedProviderId)
            : undefined;
          const selectedLabel = selectedProvider?.display_name ?? "自动选择";
          return <Field key={id}>
            <FieldLabel htmlFor={`channel-${id}`}>{label}</FieldLabel>
            <Select value={selectedProviderId ?? "automatic"} disabled={busy} onValueChange={(value) => {
              setRoutingDraft({ ...selectedRouting, [providerField]: value === "automatic" ? null : value, [modelField]: null });
            }}>
              <SelectTrigger id={`channel-${id}`} className="w-full text-base data-[size=default]:h-11 md:text-sm md:data-[size=default]:h-9">
                <SelectValue>{selectedLabel}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="automatic">自动选择</SelectItem>
                {items.filter((item) => item.is_active && item.api_key_mask && (id !== "vision" || item.capabilities.vision)).map((item) =>
                  <SelectItem key={item.id} value={item.id}>{item.display_name}</SelectItem>,
                )}
              </SelectContent>
            </Select>
            {selectedProviderId && <Input aria-label={`${label}模型覆盖`} className="h-11 text-base md:h-9 md:text-sm" autoComplete="off" maxLength={128}
              placeholder="模型覆盖（可选）" value={selectedRouting[modelField] ?? ""} disabled={busy}
              onChange={(event) => setRoutingDraft({ ...selectedRouting, [modelField]: event.target.value || null })} />}
          </Field>;
        })}
        {items.length > 0 && (
          <Button className="min-h-11 md:min-h-9" disabled={!routingDraft || busy} onClick={() => void perform(async () => {
            if (routingDraft) await saveCloudAiRouting(routingDraft);
            await refresh();
            return { ok: true, message: "场景路由已保存。" };
          })}>保存路由</Button>
        )}
      </CardContent>
    </Card>
    {editor && <ChannelEditor channel={editor === "new" ? undefined : editor} presets={channels.data?.presets ?? []}
      close={() => setEditor(null)} saved={refresh} />}
    <Dialog open={Boolean(deleting)} onOpenChange={(open) => { if (!open && !busy) setDeleting(null); }}>
      <DialogContent>
        <DialogHeader><DialogTitle>删除 {deleting?.display_name}？</DialogTitle><DialogDescription>这会删除渠道密钥，并清除相关场景绑定。</DialogDescription></DialogHeader>
        <DialogFooter><Button variant="outline" className="min-h-11 md:min-h-9" disabled={busy} onClick={() => setDeleting(null)}>取消</Button>
          <Button variant="destructive" className="min-h-11 md:min-h-9" disabled={busy} onClick={() => void perform(async () => {
            if (deleting) await deleteCloudAiProvider(deleting.id);
            setDeleting(null);
            await refresh();
            return { ok: true, message: "渠道已删除。" };
          })}>确认删除</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  </div>;
}

function Feedback({ status }: { status: Status }) {
  return <p role={status.ok ? "status" : "alert"} className={status.ok ? "text-sm text-muted-foreground" : "text-sm text-destructive"}>{status.message}</p>;
}

function ChannelEditor({ channel, presets, close, saved }: {
  channel?: CloudAiProvider; presets: CloudAiPreset[]; close: () => void; saved: () => Promise<void>;
}) {
  const [config, setConfig] = useState<CloudAiProviderConfig>(() => channel ? {
    display_name: channel.display_name, preset_vendor: channel.preset_vendor, api_format: channel.api_format,
    base_url: channel.base_url, default_model: channel.default_model, available_models: channel.available_models,
    capabilities: channel.capabilities, max_concurrency: channel.max_concurrency, is_active: channel.is_active,
  } : empty);
  const [models, setModels] = useState(config.available_models.join(", "));
  const [credential, setCredential] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<Status>();
  const preset = presets.find((item) => item.preset_vendor === config.preset_vendor);
  const ready = Boolean(config.display_name.trim() && config.base_url.trim() && config.default_model.trim() &&
    (credential.trim() || channel?.api_key_mask) && Number.isInteger(config.max_concurrency) && config.max_concurrency >= 1 && config.max_concurrency <= 20);

  function patch(changes: Partial<CloudAiProviderConfig>) {
    setConfig((previous) => ({ ...previous, ...changes }));
    setStatus(undefined);
  }
  async function submit(test: boolean) {
    setBusy(true);
    setStatus(undefined);
    try {
      const payload = { ...config, api_key: credential.trim() || undefined,
        available_models: models.split(/[,，]/).map((value) => value.trim()).filter(Boolean) };
      if (test) {
        const result = await testCloudAiProvider({ ...payload, provider_id: channel?.id });
        setStatus({ ok: result.ok, message: `${result.message}（${result.latency_ms} ms）` });
      } else {
        if (channel) await updateCloudAiProvider(channel.id, payload);
        else await createCloudAiProvider(payload);
        setCredential("");
        await saved();
        close();
      }
    } catch (error) { setStatus(errorStatus(error)); } finally { setBusy(false); }
  }

  const presetLabel = preset?.display_name ?? (config.preset_vendor === "custom" ? "第三方 API（自定义）" : config.preset_vendor);
  const formatLabel = formats[config.api_format] ?? config.api_format;

  return <Dialog open onOpenChange={(open) => { if (!open && !busy) close(); }}>
    <DialogContent className="max-h-[90dvh] overflow-y-auto max-sm:top-auto max-sm:bottom-0 max-sm:translate-y-0 max-sm:max-w-full max-sm:rounded-b-none max-sm:max-h-[92dvh] max-sm:pb-[calc(1rem+env(safe-area-inset-bottom))]">
      <DialogHeader><DialogTitle>{channel ? "编辑渠道" : "新增渠道"}</DialogTitle><DialogDescription>更改地址或协议时，请重新填写密钥。</DialogDescription></DialogHeader>
      <fieldset disabled={busy} className="grid min-w-0 gap-3">
        <Field><FieldLabel htmlFor="channel-preset">服务商预设</FieldLabel>
          <Select value={config.preset_vendor} disabled={busy} onValueChange={(value) => {
            const item = presets.find((entry) => entry.preset_vendor === value);
            if (!item) return;
            const fields = { preset_vendor: item.preset_vendor, display_name: item.display_name, base_url: item.base_url,
              api_format: item.api_format, default_model: item.default_model, capabilities: item.capabilities };
            patch(fields); setModels(item.available_models.join(", ")); setCredential("");
          }}><SelectTrigger id="channel-preset" className="w-full text-base data-[size=default]:h-11 md:text-sm md:data-[size=default]:h-9"><SelectValue>{presetLabel}</SelectValue></SelectTrigger>
            <SelectContent>{presets.map((item) => <SelectItem key={item.preset_vendor} value={item.preset_vendor}>{item.display_name}</SelectItem>)}</SelectContent>
          </Select>
        </Field>
        <Field><FieldLabel htmlFor="channel-name">渠道名称</FieldLabel><Input id="channel-name" className="h-11 text-base md:h-9 md:text-sm" value={config.display_name}
          maxLength={100} onChange={(event) => patch({ display_name: event.target.value })} /></Field>
        <Field><FieldLabel htmlFor="channel-format">接口协议</FieldLabel>
          <Select value={config.api_format} disabled={busy} onValueChange={(value) => { if (value) { patch({ api_format: value as CloudApiFormat }); setCredential(""); } }}>
            <SelectTrigger id="channel-format" className="w-full text-base data-[size=default]:h-11 md:text-sm md:data-[size=default]:h-9"><SelectValue>{formatLabel}</SelectValue></SelectTrigger>
            <SelectContent>{Object.entries(formats).map(([id, label]) => <SelectItem key={id} value={id}>{label}</SelectItem>)}</SelectContent>
          </Select>
        </Field>
        <Field><FieldLabel htmlFor="channel-address">Base URL</FieldLabel><Input id="channel-address" className="h-11 text-base md:h-9 md:text-sm" value={config.base_url}
          autoComplete="off" placeholder="https://api.example.com/v1" maxLength={512} onChange={(event) => { patch({ base_url: event.target.value }); setCredential(""); }} /></Field>
        <Field><FieldLabel htmlFor="channel-credential">API Key</FieldLabel><Input id="channel-credential" className="h-11 text-base md:h-9 md:text-sm" type="password" autoComplete="new-password"
          value={credential} placeholder={channel?.api_key_mask ? `${channel.api_key_mask} · 留空保留` : "填写 API Key"}
          onChange={(event) => { setCredential(event.target.value); setStatus(undefined); }} />
          {preset?.key_url && <a className="text-xs text-primary underline" href={preset.key_url} target="_blank" rel="noreferrer">获取密钥</a>}
        </Field>
        <Field><FieldLabel htmlFor="channel-model">默认模型</FieldLabel><Input id="channel-model" className="h-11 text-base md:h-9 md:text-sm" value={config.default_model}
          maxLength={128} onChange={(event) => patch({ default_model: event.target.value })} /></Field>
        <Field><FieldLabel htmlFor="channel-models">常用模型（逗号分隔）</FieldLabel><Input id="channel-models" className="h-11 text-base md:h-9 md:text-sm" value={models} onChange={(event) => setModels(event.target.value)} /></Field>
        <Field><FieldLabel htmlFor="channel-limit">单渠道并发</FieldLabel><Input id="channel-limit" className="h-11 text-base md:h-9 md:text-sm" type="number" inputMode="numeric" min={1} max={20}
          value={config.max_concurrency || ""} onChange={(event) => patch({ max_concurrency: Number(event.target.value) })} /></Field>
        {capabilities.map((key) => <Field key={key} orientation="horizontal" className="min-h-10 items-center"><Switch id={`channel-${key}`} checked={config.capabilities[key]}
          onCheckedChange={(checked) => patch({ capabilities: { ...config.capabilities, [key]: checked } })} /><FieldLabel htmlFor={`channel-${key}`}>{capabilityLabels[key]}</FieldLabel></Field>)}
        <Field orientation="horizontal" className="min-h-10 items-center"><Switch id="channel-enabled" checked={config.is_active} onCheckedChange={(checked) => patch({ is_active: checked })} />
          <FieldLabel htmlFor="channel-enabled">启用渠道</FieldLabel></Field>
      </fieldset>
      {status && <Feedback status={status} />}
      <DialogFooter><Button variant="outline" className="min-h-11 md:min-h-9" disabled={busy || !ready} onClick={() => void submit(true)}>测试连接</Button>
        <Button className="min-h-11 md:min-h-9" disabled={busy || !ready} onClick={() => void submit(false)}>保存渠道</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}
