"use client";

import * as React from "react";
import { ArrowLeftIcon, CalendarDaysIcon, CandlestickChartIcon, EyeIcon, EyeOffIcon, LoaderCircleIcon, MoonIcon, ShieldCheckIcon, SunIcon, WalletCardsIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { ComplianceNotice } from "@/components/compliance-notice";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { authErrorMessage, useAuth } from "@/features/auth/auth-context";
import { IS_CLOUD_MODE } from "@/lib/app-mode";
import { cn } from "@/lib/utils";

type Mode = "signin" | "signup" | "reset";
type Action = "google" | "form";

const capabilities = [
  { icon: WalletCardsIcon, title: "持仓与交易流水", text: "手动记账或核对券商截图后入账，自动计算持仓成本与浮动盈亏。" },
  { icon: CalendarDaysIcon, title: "AI 日历与量化研究", text: "按需连接自己的 AI 模型；量化任务在后台运行，可稍后回来查看。" },
  { icon: ShieldCheckIcon, title: "账号隔离与密钥加密", text: "数据按账号隔离，API 密钥在服务端加密保存，界面仅显示掩码。" },
];

export default function LoginPage() {
  const auth = useAuth();
  const router = useRouter();
  const { resolvedTheme, setTheme } = useTheme();
  const [mode, setMode] = React.useState<Mode>("signin");
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [showPassword, setShowPassword] = React.useState(false);
  const [busyAction, setBusyAction] = React.useState<Action | null>(null);
  const [feedback, setFeedback] = React.useState<{ message: string; error?: boolean }>();
  const focusEmail = React.useRef(false);
  const emailInput = React.useRef<HTMLInputElement>(null);
  const isReset = mode === "reset";
  const isSignup = mode === "signup";
  const busy = busyAction !== null;
  const isSetupReady = auth.configured && !auth.initializationError;
  const canSubmit = !auth.loading && isSetupReady && !busy;

  React.useEffect(() => {
    if (!IS_CLOUD_MODE || auth.user) router.replace("/");
  }, [auth.user, router]);

  React.useEffect(() => {
    if (!focusEmail.current) return;
    focusEmail.current = false;
    emailInput.current?.focus();
  }, [mode]);

  function switchMode(next: Mode) {
    if (busy || next === mode) return;
    focusEmail.current = isReset || next === "reset";
    setMode(next);
    setFeedback(undefined);
    setPassword("");
    setShowPassword(false);
  }

  async function perform(kind: Action, action: () => Promise<void>, success?: string) {
    if (!canSubmit) return;
    setBusyAction(kind);
    setFeedback(undefined);
    try {
      await action();
      if (success) setFeedback({ message: success });
    } catch (error) {
      setFeedback({ message: authErrorMessage(error), error: true });
    } finally {
      setBusyAction(null);
    }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const address = email.trim();
    if (mode === "signin") void perform("form", () => auth.signInWithEmail(address, password));
    if (mode === "signup") void perform("form", () => auth.signUpWithEmail(address, password));
    if (mode === "reset") void perform("form", () => auth.resetPassword(address), "如果该邮箱已注册，你将收到密码重置邮件。");
  }

  if (!IS_CLOUD_MODE || auth.user) return null;

  const form = (
    <form className="grid gap-3.5" onSubmit={submit} aria-busy={busyAction === "form"}>
      <Field>
        <FieldLabel htmlFor="login-email">邮箱</FieldLabel>
        <Input ref={emailInput} id="login-email" name="email" type="email" inputMode="email" autoComplete="email" autoCapitalize="none" placeholder="name@example.com" required value={email} onChange={(event) => setEmail(event.target.value)} className="h-11 text-base md:text-sm" />
      </Field>
      {!isReset && <Field>
        <div className="flex items-center justify-between gap-2">
          <FieldLabel htmlFor="login-password">密码</FieldLabel>
          {!isSignup && <Button type="button" variant="ghost" size="xs" disabled={busy} onClick={() => switchMode("reset")} className="px-1 text-muted-foreground hover:text-foreground">忘记密码？</Button>}
        </div>
        <div className="relative">
          <Input id="login-password" name="password" type={showPassword ? "text" : "password"} autoComplete={isSignup ? "new-password" : "current-password"} placeholder={isSignup ? "至少 6 个字符" : "输入登录密码"} minLength={isSignup ? 6 : undefined} spellCheck={false} autoCapitalize="none" required value={password} onChange={(event) => setPassword(event.target.value)} className="h-11 pr-12 text-base md:text-sm" />
          <Button type="button" variant="ghost" size="icon-sm" disabled={busy} onClick={() => setShowPassword((current) => !current)} aria-label={showPassword ? "隐藏密码" : "显示密码"} className="absolute top-1/2 right-1 size-9 -translate-y-1/2 text-muted-foreground hover:text-foreground">
            {showPassword ? <EyeOffIcon aria-hidden /> : <EyeIcon aria-hidden />}
          </Button>
        </div>
        {isSignup && <p className="text-xs text-muted-foreground">密码不少于 6 个字符，之后可通过邮箱重置。</p>}
      </Field>}
      <Button type="submit" size="lg" className="mt-1 h-11 w-full font-medium" disabled={!canSubmit}>
        {busyAction === "form" && <LoaderCircleIcon className="size-4 motion-safe:animate-spin" aria-hidden />}
        {busyAction === "form" ? "处理中…" : isSignup ? "创建账号" : isReset ? "发送重置邮件" : "登录"}
      </Button>
      {isReset && <Button type="button" variant="ghost" className="h-10 w-full text-muted-foreground" disabled={busy} onClick={() => switchMode("signin")}>想起密码了？返回登录</Button>}
    </form>
  );

  return (
    <main className="grid min-h-svh bg-background text-foreground lg:grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)]">
      <section aria-label="持仓手记简介" className="relative hidden flex-col justify-between overflow-hidden border-r border-border/80 bg-muted/35 p-10 lg:flex xl:p-14">
        <div aria-hidden className="pointer-events-none absolute inset-0 bg-[radial-gradient(var(--border)_1px,transparent_1px)] [background-size:24px_24px] opacity-60 [mask-image:linear-gradient(to_bottom,black_15%,transparent_95%)]" />
        <Brand className="relative z-10" />
        <div className="relative z-10 my-auto flex max-w-md flex-col gap-7 py-8">
          <span className="inline-flex w-fit items-center gap-2 rounded-full border border-border/80 bg-background/85 px-3 py-1 text-xs font-medium text-muted-foreground shadow-2xs"><span className="size-1.5 rounded-full bg-price-up" aria-hidden />个人投资记录与复盘工作台</span>
          <div className="grid gap-3">
            <p className="text-3xl leading-[1.22] font-semibold tracking-tight xl:text-[2.25rem]">记下每一笔交易，<br />回看每一次判断。</p>
            <p className="text-sm leading-7 text-muted-foreground">把持仓、多市场自选、AI 分析与量化研究收在同一本私密手记里，桌面和手机都能接着看。</p>
          </div>
          <ul className="grid gap-3">
            {capabilities.map(({ icon: Icon, title, text }) => (
              <li key={title} className="flex items-start gap-3.5 rounded-xl border border-border/70 bg-background/80 p-3.5 shadow-2xs backdrop-blur-xs">
                <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted text-foreground"><Icon className="size-4" aria-hidden /></span>
                <div className="grid gap-1"><p className="text-sm font-medium">{title}</p><p className="text-xs leading-relaxed text-muted-foreground">{text}</p></div>
              </li>
            ))}
          </ul>
        </div>
        <div className="relative z-10 flex items-center justify-between gap-4 border-t border-border/70 pt-5 text-xs text-muted-foreground">
          <span className="tracking-wider">记账 · 看盘 · 研判 · 复盘</span><span>桌面与手机同步</span>
        </div>
      </section>
      <section className="flex min-w-0 flex-col justify-between px-4 pt-[calc(1rem+env(safe-area-inset-top))] pb-[calc(1.25rem+env(safe-area-inset-bottom))] sm:px-6 lg:px-12 xl:px-16">
        <div className="mx-auto flex w-full max-w-[410px] items-center justify-between lg:max-w-none lg:justify-end">
          <Brand className="lg:hidden" />
          <Button type="button" variant="ghost" size="icon-sm" className="size-11 text-muted-foreground" aria-label="切换主题" onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}>
            <SunIcon className="hidden dark:block" aria-hidden /><MoonIcon className="dark:hidden" aria-hidden />
          </Button>
        </div>
        <div className="mx-auto my-auto flex w-full max-w-[410px] flex-col gap-5 py-6">
          <p className="px-1 text-xs text-muted-foreground lg:hidden">个人持仓记录、多市场看板与 AI 复盘工作台</p>
          <Card className="rounded-2xl border border-border/80 bg-card py-6 shadow-sm ring-0">
            <CardHeader className="gap-1.5 px-5 sm:px-6">
              {isReset && <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => switchMode("signin")} className="w-fit px-1 text-muted-foreground"><ArrowLeftIcon aria-hidden />返回登录</Button>}
              <CardTitle className="text-xl font-semibold tracking-tight"><h1>{isSignup ? "创建个人账号" : isReset ? "重置登录密码" : "登录持仓手记"}</h1></CardTitle>
              <CardDescription className="leading-relaxed">{isSignup ? "注册独立云端账号，多端同步持仓与研究手记。" : isReset ? "输入注册邮箱，我们将向你发送密码重置链接。" : "访问你的交易流水、自选与投资复盘记录。"}</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4 px-5 sm:px-6">
              {!isSetupReady && <Alert><AlertDescription>{auth.initializationError ? "无法初始化登录服务，请检查 Firebase 配置。" : "尚未配置 Firebase Authentication。完成项目配置后即可登录。"}</AlertDescription></Alert>}
              {feedback && <Alert variant={feedback.error ? "destructive" : "default"} role={feedback.error ? "alert" : "status"}><AlertDescription>{feedback.message}</AlertDescription></Alert>}
              {isReset ? form : <>
                <Button type="button" variant="outline" size="lg" className="h-11 w-full gap-2.5" disabled={!canSubmit} onClick={() => void perform("google", auth.signInWithGoogle)}>
                  <GoogleIcon />{busyAction === "google" ? "正在连接 Google…" : "使用 Google 登录"}
                </Button>
                <div className="flex items-center gap-3">
                  <Separator className="flex-1" /><span className="text-xs text-muted-foreground">或使用邮箱</span><Separator className="flex-1" />
                </div>
                <Tabs value={mode} onValueChange={(value) => { if (value === "signin" || value === "signup") switchMode(value); }} className="gap-4">
                  <TabsList aria-label="邮箱账号操作" className="grid min-h-10 w-full grid-cols-2">
                    <TabsTrigger value="signin" disabled={busy}>邮箱登录</TabsTrigger>
                    <TabsTrigger value="signup" disabled={busy}>创建账号</TabsTrigger>
                  </TabsList>
                  <TabsContent value="signin">{!isSignup && form}</TabsContent>
                  <TabsContent value="signup">{isSignup && form}</TabsContent>
                </Tabs>
              </>}
            </CardContent>
          </Card>
          <footer className="rounded-xl border border-border/60 bg-muted/25 px-4 py-3.5"><ComplianceNotice compact /></footer>
        </div>
        <p className="hidden text-center text-xs text-muted-foreground lg:block">持仓手记 · 个人投资复盘与研究工作台</p>
      </section>
    </main>
  );
}

function Brand({ className }: { className?: string }) {
  return <div className={cn("flex items-center gap-3", className)}>
    <span className="flex size-9 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-xs"><CandlestickChartIcon className="size-5" aria-hidden /></span>
    <span className="grid gap-0.5 leading-tight"><span className="text-base font-semibold tracking-tight">持仓手记</span><span className="font-mono text-xs text-muted-foreground">DCA Journal</span></span>
  </div>;
}

function GoogleIcon() {
  return <svg viewBox="0 0 48 48" className="size-4 shrink-0" aria-hidden="true">
    <path fill="#4285F4" d="M43.6 24.5c0-1.4-.1-2.8-.4-4.1H24v7.8h11a9.4 9.4 0 0 1-4.1 6.2v5h6.6c3.9-3.5 6.1-8.7 6.1-14.9z" />
    <path fill="#34A853" d="M24 44c5.5 0 10.1-1.8 13.5-4.6l-6.6-5c-1.8 1.2-4.2 1.9-6.9 1.9-5.3 0-9.8-3.6-11.4-8.4H5.8v5.2A20 20 0 0 0 24 44z" />
    <path fill="#FBBC05" d="M12.6 27.9a12 12 0 0 1 0-7.8v-5.2H5.8a20 20 0 0 0 0 18.2l6.8-5.2z" />
    <path fill="#EA4335" d="M24 11.7c3 0 5.7 1 7.8 3l5.8-5.8A19.2 19.2 0 0 0 24 4 20 20 0 0 0 5.8 14.9l6.8 5.2c1.6-4.8 6.1-8.4 11.4-8.4z" />
  </svg>;
}
