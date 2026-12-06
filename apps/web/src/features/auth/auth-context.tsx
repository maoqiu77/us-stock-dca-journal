"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import * as React from "react";
import { cloudDraftPrefix, getFirebasePublicConfig, IS_CLOUD_MODE } from "@/lib/app-mode";
import { registerAuthTokenGetter, registerUnauthorizedHandler } from "./auth-client";

export type Account = { uid: string; email: string | null; displayName: string | null };
const localUser: Account = { uid: "local-default", email: "local@localhost", displayName: "本地用户" };

function clearBrowserState(uid: string) {
  const prefix = `${cloudDraftPrefix(uid)}:`;
  try {
    for (const key of Object.keys(localStorage)) {
      if (key.startsWith(prefix)) localStorage.removeItem(key);
    }
    for (const key of ["ai-journal-prefill-key", "quant-prefill-key"]) localStorage.removeItem(key);
    for (const key of ["ai-journal-session", "ai-journal-pending-snapshot", "ai-journal-pending-user-record"]) {
      sessionStorage.removeItem(key);
    }
  } catch {
    // Storage may be disabled. Authentication and cache cleanup still complete.
  }
}

type AuthState = {
  user: Account | null;
  loading: boolean;
  configured: boolean;
  initializationError: boolean;
  signInWithGoogle: () => Promise<void>;
  signInWithEmail: (email: string, password: string) => Promise<void>;
  signUpWithEmail: (email: string, password: string) => Promise<void>;
  resetPassword: (email: string) => Promise<void>;
  signOut: () => Promise<void>;
};

const AuthContext = React.createContext<AuthState | null>(null);

async function cloudSdk() {
  const [{ getCloudAuth }, sdk] = await Promise.all([import("./firebase"), import("firebase/auth")]);
  const auth = getCloudAuth();
  if (!auth) throw new Error("云端登录尚未配置。");
  return { auth, sdk };
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const { configured } = getFirebasePublicConfig();
  const [user, setUser] = React.useState<Account | null>(IS_CLOUD_MODE ? null : localUser);
  const [loading, setLoading] = React.useState(IS_CLOUD_MODE && configured);
  const [initializationError, setInitializationError] = React.useState(false);
  const activeUid = React.useRef<string | null>(null);
  const signingOut = React.useRef(false);

  const signOut = React.useCallback(async () => {
    if (!IS_CLOUD_MODE || signingOut.current) return;
    signingOut.current = true;
    try {
      const { auth, sdk } = await cloudSdk();
      await sdk.signOut(auth);
      router.replace("/login");
    } finally {
      signingOut.current = false;
    }
  }, [router]);

  React.useEffect(() => {
    if (!IS_CLOUD_MODE || !configured) return;
    let disposed = false;
    let unsubscribe: (() => void) | undefined;
    registerUnauthorizedHandler(() => { void signOut().catch(() => setInitializationError(true)); });
    void cloudSdk().then(({ auth, sdk }) => {
      if (disposed) return;
      unsubscribe = sdk.onIdTokenChanged(auth, (current) => {
        if (disposed) return;
        const uid = current?.uid ?? null;
        if (activeUid.current !== uid) {
          if (activeUid.current) clearBrowserState(activeUid.current);
          queryClient.clear();
          activeUid.current = uid;
          registerAuthTokenGetter(current ? (force) => current.getIdToken(force) : null);
        }
        setUser(current ? { uid: current.uid, email: current.email, displayName: current.displayName } : null);
        setLoading(false);
      });
    }).catch(() => {
      if (!disposed) {
        setInitializationError(true);
        setLoading(false);
      }
    });
    return () => {
      disposed = true;
      activeUid.current = null;
      unsubscribe?.();
      registerAuthTokenGetter(null);
      registerUnauthorizedHandler(null);
    };
  }, [configured, queryClient, signOut]);

  const value: AuthState = {
    user, loading, configured, initializationError, signOut,
    async signInWithGoogle() {
      const { auth, sdk } = await cloudSdk();
      await sdk.signInWithPopup(auth, new sdk.GoogleAuthProvider());
    },
    async signInWithEmail(email, password) {
      const { auth, sdk } = await cloudSdk();
      await sdk.signInWithEmailAndPassword(auth, email, password);
    },
    async signUpWithEmail(email, password) {
      const { auth, sdk } = await cloudSdk();
      await sdk.createUserWithEmailAndPassword(auth, email, password);
    },
    async resetPassword(email) {
      const { auth, sdk } = await cloudSdk();
      await sdk.sendPasswordResetEmail(auth, email);
    },
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = React.useContext(AuthContext);
  if (!context) throw new Error("useAuth requires AuthProvider");
  return context;
}

const authErrors: Record<string, string> = {
  "auth/invalid-credential": "邮箱或密码不正确。",
  "auth/invalid-email": "请输入有效的邮箱地址。",
  "auth/email-already-in-use": "此邮箱已注册，请登录或重置密码。",
  "auth/weak-password": "密码不符合要求，请设置更长的密码。",
  "auth/popup-closed-by-user": "登录窗口已关闭，可以重新尝试。",
  "auth/popup-blocked": "浏览器阻止了登录窗口，请允许弹出窗口后重试。",
  "auth/too-many-requests": "操作过于频繁，请稍后重试。",
  "auth/network-request-failed": "网络连接失败，请稍后重试。",
  "auth/unauthorized-domain": "当前域名尚未加入 Firebase 登录授权列表。",
  "auth/operation-not-allowed": "此登录方式尚未启用。",
};

export function authErrorMessage(error: unknown) {
  const code = typeof error === "object" && error && "code" in error ? String(error.code) : "";
  return authErrors[code] ?? "登录服务暂不可用，请稍后重试。";
}
