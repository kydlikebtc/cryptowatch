import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { APP_CONFIG } from "../config.ts";
import type { Me } from "../data/auth.ts";
import { UnauthorizedError, onUnauthorized } from "../data/http.ts";
import { createLogger } from "../lib/logger.ts";
import { ExtraBlocksContext, useExtraBlocksStore } from "./extraBlocks.ts";
import { useSyncScopeEffect } from "./pageScope.ts";
import { useServices } from "./servicesContext.ts";
import type { AppServices } from "./servicesContext.ts";
import { SessionContext } from "./sessionContext.ts";
import type { SessionApi, SessionState } from "./sessionContext.ts";

const log = createLogger("app.session");

type Auth = AppServices["auth"];

const ANON: SessionState = { status: "anon", notice: null, loginError: null };

/** 向服务器确认会话。onFailure 决定「连不上」时落到哪个状态。 */
async function resolveSession(auth: Auth, onFailure: SessionState): Promise<SessionState> {
  try {
    return { status: "authed", me: await auth.fetchMe() };
  } catch (error) {
    if (error instanceof UnauthorizedError) return ANON;
    log.warn("session.me_failed", { error, fallback: onFailure.status });
    return onFailure;
  }
}

async function loginWithCode(auth: Auth, code: string): Promise<SessionState> {
  const result = await auth.login(code);
  log.info("session.code_link_login", { ok: result.ok });
  if (!result.ok) return { status: "anon", notice: null, loginError: result.reason };
  return resolveSession(auth, { status: "unreachable" });
}

/**
 * 启动时确定会话。带码链接只在「当前没有登录」时自动登录；
 * 已经登录的话把码挂起，交给用户决定是否切换（防止被一条链接悄悄换号）。
 */
async function bootstrap(auth: Auth, initialCode: string | null): Promise<SessionState> {
  const current = await resolveSession(auth, { status: "unreachable" });
  if (initialCode === null) return current;
  if (current.status === "authed") {
    log.info("session.code_link_held", { label: current.me?.label ?? null });
    return { ...current, pendingCode: initialCode };
  }
  return loginWithCode(auth, initialCode);
}

/** 订阅信息刷新后保留挂起的带码链接。 */
function withMe(prev: SessionState, me: Me): SessionState {
  return prev.status === "authed" ? { ...prev, me } : prev;
}

function usePendingCode(
  auth: Auth,
  state: SessionState,
  setState: React.Dispatch<React.SetStateAction<SessionState>>,
): Pick<SessionApi, "switchToPendingCode" | "dismissPendingCode"> {
  const pendingCode = state.status === "authed" ? state.pendingCode : undefined;

  const switchToPendingCode = useCallback(async () => {
    if (pendingCode === undefined) return;
    log.info("session.code_link_switch_confirmed", {});
    setState({ status: "checking", viaCode: true });
    try {
      await auth.logout();
    } catch (error) {
      // 退出失败也继续：登录成功会换发新会话，旧会话留给服务端过期。
      log.warn("session.switch_logout_failed", { error });
    }
    setState(await loginWithCode(auth, pendingCode));
  }, [auth, pendingCode, setState]);

  const dismissPendingCode = useCallback(() => {
    log.info("session.code_link_dismissed", {});
    setState((prev) => (prev.status === "authed" ? { status: "authed", me: prev.me } : prev));
  }, [setState]);

  return { switchToPendingCode, dismissPendingCode };
}

function useSessionEffects(
  state: SessionState,
  setState: React.Dispatch<React.SetStateAction<SessionState>>,
): void {
  const services = useServices();
  const authed = state.status === "authed";
  const anon = state.status === "anon";

  // 任何接口返回 401：回到登录页。
  useEffect(
    () =>
      onUnauthorized(() => {
        setState((prev) =>
          prev.status === "authed" ? { status: "anon", notice: "expired", loginError: null } : prev,
        );
      }),
    [setState],
  );

  // 登录后才开始同步数据，并定期刷新订阅信息（设备数会变）。
  useEffect(() => {
    if (!authed) return undefined;
    const stopSync = services.startSync();
    const timer = setInterval(() => {
      services.auth
        .fetchMe()
        .then((me) => {
          setState((prev) => withMe(prev, me));
        })
        .catch((error: unknown) => {
          log.warn("session.me_refresh_failed", { error });
        });
    }, APP_CONFIG.sync.meRefreshMs);
    return () => {
      stopSync();
      clearInterval(timer);
    };
  }, [authed, services, setState]);

  // 离开登录态时清掉内存里的数据。
  useEffect(() => {
    if (!anon) return;
    services.blockStore.reset();
    services.priceStore.reset();
  }, [anon, services]);
}

export interface SessionProviderProps {
  /** 从 `/#code=` 读到的订阅码（已从地址栏清除）。 */
  readonly initialCode: string | null;
  readonly children: ReactNode;
}

export function SessionProvider({ initialCode, children }: SessionProviderProps) {
  const { auth } = useServices();
  const [state, setState] = useState<SessionState>({
    status: "checking",
    viaCode: initialCode !== null,
  });
  const started = useRef(false);

  useEffect(() => {
    // StrictMode 下 effect 会跑两遍；带码登录只能发一次。
    if (started.current) return;
    started.current = true;
    void bootstrap(auth, initialCode).then(setState);
  }, [auth, initialCode]);

  // 订阅范围跟着路由走；排在启动同步的 effect 之前，同步一启动拿到的就是当前页面的范围。
  const extraBlocks = useExtraBlocksStore();
  useSyncScopeEffect(extraBlocks);
  useSessionEffects(state, setState);

  const login = useCallback<SessionApi["login"]>(
    async (code) => {
      const result = await auth.login(code);
      if (result.ok) setState(await resolveSession(auth, { status: "authed", me: null }));
      return result;
    },
    [auth],
  );

  const logout = useCallback<SessionApi["logout"]>(async () => {
    await auth.logout();
    setState({ status: "anon", notice: "signed_out", loginError: null });
  }, [auth]);

  const retry = useCallback(() => {
    setState({ status: "checking", viaCode: false });
    void resolveSession(auth, { status: "unreachable" }).then(setState);
  }, [auth]);

  const pending = usePendingCode(auth, state, setState);

  const api = useMemo<SessionApi>(
    () => ({ state, login, logout, retry, ...pending }),
    [state, login, logout, retry, pending],
  );
  return (
    <SessionContext value={api}>
      <ExtraBlocksContext value={extraBlocks}>{children}</ExtraBlocksContext>
    </SessionContext>
  );
}
