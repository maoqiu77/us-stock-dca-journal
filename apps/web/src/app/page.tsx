import { AuthGuard } from "@/features/auth/auth-guard";
import { PlatformWorkspace } from "@/features/platform/platform-workspace";

export default function Home() {
  return <AuthGuard><PlatformWorkspace /></AuthGuard>;
}
