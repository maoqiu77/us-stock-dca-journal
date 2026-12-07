import { cn } from "@/lib/utils";

export function ComplianceNotice({ compact = false }: { compact?: boolean }) {
  return (
    <section aria-label="投资与隐私说明" className={cn("grid gap-2 leading-relaxed text-muted-foreground", compact ? "text-xs" : "rounded-lg border p-4 text-sm")}>
      <p><strong className="text-foreground">投资免责声明：</strong>本平台仅用于个人持仓记录、复盘与公开信息研究，不构成投资建议，也不是券商交易客户端，不执行委托下单或资金划转。</p>
      <p><strong className="text-foreground">数据隐私说明：</strong>持仓、交易流水、自选、AI 对话与量化报告按账号隔离存储。AI API Key 在云端加密保存，只显示掩码，仅用于转发你主动发起的 AI 请求。FRED 密钥同样加密，仅用于相关研究数据请求。</p>
    </section>
  );
}
