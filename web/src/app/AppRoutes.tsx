import type { ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router";

import { Footer } from "../components/Footer.tsx";
import { StateView } from "../components/StateView.tsx";
import { LoginPage } from "../pages/LoginPage.tsx";
import { SqueezePage } from "../pages/SqueezePage.tsx";
import { TerminalPage } from "../pages/TerminalPage.tsx";
import { AppAlerts } from "./AppAlerts.tsx";
import { AppShell } from "./AppShell.tsx";
import { useSession } from "./sessionContext.ts";

const HOME = "/squeeze";
const LOGIN = "/login";

/** 会话未确定时的整页状态；确定后返回 null。 */
function PendingScreen() {
  const { state, retry } = useSession();
  if (state.status === "checking") {
    const title = state.viaCode ? "正在使用链接中的订阅码登录…" : "正在验证会话…";
    return <StateView kind="loading" size="page" title={title} />;
  }
  if (state.status === "unreachable") {
    return (
      <StateView
        kind="error"
        size="page"
        title="无法连接服务器"
        detail="请检查网络，或稍后再试。"
        action={
          <button type="button" className="btn btn--primary" onClick={retry}>
            重试
          </button>
        }
      />
    );
  }
  return null;
}

function RequireAuth({ children }: { readonly children: ReactNode }) {
  const { state } = useSession();
  if (state.status === "authed") return children;
  if (state.status === "anon") return <Navigate to={LOGIN} replace />;
  return <PendingScreen />;
}

function LoginRoute() {
  const { state } = useSession();
  if (state.status === "authed") return <Navigate to={HOME} replace />;
  if (state.status === "anon") return <LoginPage />;
  return <PendingScreen />;
}

/** 路由表。任何未知路径都回到默认页（妖币雷达）。 */
export function AppRoutes() {
  return (
    <div className="app">
      <Routes>
        <Route path={LOGIN} element={<LoginRoute />} />
        <Route
          element={
            <RequireAuth>
              <AppAlerts>
                <AppShell />
              </AppAlerts>
            </RequireAuth>
          }
        >
          <Route path={HOME} element={<SqueezePage />} />
          <Route path="/terminal" element={<TerminalPage />} />
        </Route>
        <Route path="*" element={<Navigate to={HOME} replace />} />
      </Routes>
      <Footer />
    </div>
  );
}
