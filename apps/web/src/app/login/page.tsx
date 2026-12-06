"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { ComplianceNotice } from "@/components/compliance-notice";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { authErrorMessage, useAuth } from "@/features/auth/auth-context";
import { IS_CLOUD_MODE } from "@/lib/app-mode";

type Mode = "signin" | "signup" | "reset";

export default function LoginPage() {
  const auth = useAuth();
  const router = useRouter();
  const [mode, setMode] = React.useState<Mode>("signin");
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [feedback, setFeedback] = React.useState<{ message: string; error?: boolean }>();
  const isReset = mode === "reset";
  const isSetupReady = auth.configured && !auth.initializationError;
  const canSubmit = !auth.loading && isSetupReady && !busy;

  React.useEffect(() => {
    if (!IS_CLOUD_MODE || auth.user) router.replace("/");
  }, [auth.user, router]);

  async function perform(action: () => Promise<void>, success?: string) {
    setBusy(true);
    setFeedback(undefined);
    try {
      await action();
      if (success) setFeedback({ message: success });
    } catch (error) {
      setFeedback({ message: authErrorMessage(error), error: true });
    } finally {
      setBusy(false);
    }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const address = email.trim();
    if (mode === "signin") void perform(() => auth.signInWithEmail(address, password));
    if (mode === "signup") void perform(() => auth.signUpWithEmail(address, password));
    if (mode === "reset") void perform(() => auth.resetPassword(address), "如果该邮箱已注册，你将收到密码重置邮件。");
  }

  if (!IS_CLOUD_MODE || auth.user) return null;
  return (
    <main className="grid min-h-svh place-items-center bg-muted/30 px-4 pt-[calc(1rem+env(safe-area-inset-top))] pb-[calc(1rem+env(safe-area-inset-bottom))]">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle>登录持仓手记</CardTitle>
          <CardDescription>访问你的交易流水、自选和投资手记。</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4">
          {!isSetupReady && (
            <Alert><AlertDescription>{auth.initializationError ? "无法初始化登录服务，请检查 Firebase 配置。" : "尚未配置 Firebase Authentication。完成项目配置后即可登录。"}</AlertDescription></Alert>
          )}
          {feedback && <Alert variant={feedback.error ? "destructive" : "default"} role="status"><AlertDescription>{feedback.message}</AlertDescription></Alert>}
          <Button variant="outline" disabled={!canSubmit} onClick={() => void perform(auth.signInWithGoogle)}>使用 Google 登录</Button>
          <Separator />
          <Tabs value={mode} onValueChange={(value: Mode) => { setMode(value); setFeedback(undefined); setPassword(""); }}>
            <TabsList className="w-full">
              <TabsTrigger value="signin" disabled={busy}>邮箱登录</TabsTrigger>
              <TabsTrigger value="signup" disabled={busy}>注册</TabsTrigger>
              <TabsTrigger value="reset" disabled={busy}>忘记密码</TabsTrigger>
            </TabsList>
          </Tabs>
          <form className="grid gap-3" onSubmit={submit}>
            <Field>
              <FieldLabel htmlFor="login-email">邮箱</FieldLabel>
              <Input id="login-email" type="email" autoComplete="email" required value={email} onChange={(event) => setEmail(event.target.value)} className="text-base" />
            </Field>
            {!isReset && <Field>
              <FieldLabel htmlFor="login-password">密码</FieldLabel>
              <Input id="login-password" type="password" autoComplete={mode === "signin" ? "current-password" : "new-password"} minLength={mode === "signup" ? 6 : undefined} required value={password} onChange={(event) => setPassword(event.target.value)} className="text-base" />
            </Field>}
            <Button type="submit" disabled={!canSubmit}>{busy ? "处理中…" : mode === "signup" ? "创建账号" : isReset ? "发送重置邮件" : "登录"}</Button>
          </form>
          <ComplianceNotice compact />
        </CardContent>
      </Card>
    </main>
  );
}
