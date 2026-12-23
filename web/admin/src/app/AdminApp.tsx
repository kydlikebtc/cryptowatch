import { useEffect, useState } from "react";

import { StateView } from "../../../src/components/StateView.tsx";
import { UnauthorizedError, onUnauthorized } from "../../../src/data/http.ts";
import { createLogger } from "../../../src/lib/logger.ts";
import { fetchCodes } from "../api/client.ts";
import { describeError } from "../api/messages.ts";
import { LoginPage } from "../pages/LoginPage.tsx";
import { AdminShell } from "./AdminShell.tsx";

const log = createLogger("admin.gate");

type Gate =
  | { readonly status: "checking" }
  | { readonly status: "unreachable"; readonly message: string }
  | { readonly status: "anon"; readonly notice: string | null }
  | { readonly status: "authed" };

const CHECKING: Gate = { status: "checking" };
const EXPIRED = "会话已失效，请重新登录。";
const SIGNED_OUT = "已退出登录。";

/** 会话 Cookie 是 HttpOnly 的，页面读不到，只能请求一次接口来判断登录了没有。 */
function useGate() {
  const [gate, setGate] = useState<Gate>(CHECKING);

  useEffect(
    () =>
      onUnauthorized(() => {
        // 本来就没登录过（首次打开）不算「失效」，不必提示。
        setGate((g) => (g.status === "anon" ? g : { status: "anon", notice: g.status === "authed" ? EXPIRED : null }));
      }),
    [],
  );

  const checking = gate.status === "checking";
  useEffect(() => {
    if (!checking) return undefined;
    let active = true;
    fetchCodes().then(
      () => {
        if (active) setGate({ status: "authed" });
      },
      (error: unknown) => {
        if (!active || error instanceof UnauthorizedError) return; // 401 已由上面处理
        log.warn("probe_failed", { error });
        setGate({ status: "unreachable", message: describeError(error) });
      },
    );
    return () => {
      active = false;
    };
  }, [checking]);

  return { gate, setGate };
}

/** 没有会话就只渲染登录页；离开登录状态时整棵页面树卸载，页面里的明文与数据随之丢弃。 */
export function AdminApp() {
  const { gate, setGate } = useGate();
  if (gate.status === "authed") {
    return (
      <AdminShell
        onSignedOut={() => {
          setGate({ status: "anon", notice: SIGNED_OUT });
        }}
      />
    );
  }
  if (gate.status === "anon") {
    return (
      <LoginPage
        notice={gate.notice}
        onSignedIn={() => {
          setGate({ status: "authed" });
        }}
      />
    );
  }
  if (gate.status === "checking") {
    return (
      <div className="app">
        <StateView kind="loading" size="page" title="正在确认登录状态" />
      </div>
    );
  }
  const retry = (
    <button
      type="button"
      className="btn"
      onClick={() => {
        setGate(CHECKING);
      }}
    >
      重试
    </button>
  );
  return (
    <div className="app">
      <StateView kind="error" size="page" title="打不开管理后台" detail={gate.message} action={retry} />
    </div>
  );
}
