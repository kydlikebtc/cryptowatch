import { createContext, use } from "react";

import type { LoginFailure, LoginResult, Me } from "../data/auth.ts";

export type SessionState =
  /** 正在确认会话；viaCode 表示正在用带码链接自动登录。 */
  | { readonly status: "checking"; readonly viaCode: boolean }
  | {
      readonly status: "authed";
      readonly me: Me | null;
      /**
       * 已登录时又打开了带码链接：链接里的码先留在内存里，等用户确认是否切换。
       * 不自动登录——否则别人发来的一条链接就能把当前会话悄悄换成对方的订阅。
       */
      readonly pendingCode?: string;
    }
  | {
      readonly status: "anon";
      /** 为什么回到了登录页。 */
      readonly notice: "expired" | "signed_out" | null;
      /** 带码链接自动登录失败的原因。 */
      readonly loginError: LoginFailure | null;
    }
  /** 连不上服务器，无法判断是否已登录。 */
  | { readonly status: "unreachable" };

export interface SessionApi {
  readonly state: SessionState;
  readonly login: (code: string) => Promise<LoginResult>;
  readonly logout: () => Promise<void>;
  readonly retry: () => void;
  /** 确认切换：先退出当前会话，再用带码链接里的码登录。 */
  readonly switchToPendingCode: () => Promise<void>;
  /** 保持当前登录，丢弃带码链接里的码。 */
  readonly dismissPendingCode: () => void;
}

export const SessionContext = createContext<SessionApi | null>(null);

export function useSession(): SessionApi {
  const api = use(SessionContext);
  if (!api) throw new Error("useSession 必须在 SessionProvider 内使用");
  return api;
}
